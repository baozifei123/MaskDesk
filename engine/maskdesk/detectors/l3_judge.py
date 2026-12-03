from __future__ import annotations

import json
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

from maskdesk.detectors.l3_llm_audit import LLMAuditConfig
from maskdesk.models import DetectionSource, JudgeReport, JudgeVerdict, ScanFinding

# Strong deterministic sources bypass LLM judgement completely (0 latency, 0 hallucination risk).
_STRONG_DETERMINISTIC_SOURCES = {
    DetectionSource.L1_REGEX,
    DetectionSource.L1_DICTIONARY,
    DetectionSource.MANUAL,
}

_JUDGE_SYSTEM_PROMPT = (
    "你是商业文档脱敏质量裁决员。请结合上下文判断候选词是否需要脱敏：\n"
    "A = 真实敏感实体且边界完整（具体公司/企业简称/客户/供应商/自然人姓名/具体街道园区地址/保密项目代号），必须脱敏\n"
    "B = 明显误报（表格列头如金额/合计/序号/客户名称、通用业务或产品词如工业控制器/净利润/营收、职位头衔如财务总监/法定代表人、公共监管机构或法律法规如中国证监会/财政部/上交所/审计准则），不应脱敏\n"
    "C = 边界不准确（包含真实敏感实体，但前后多抓了动词/标点如“委托星河科技”，或漏抓了上下文中紧邻的前字/后字如只抓到“星河科技”漏了“杭州/有限公司”、只抓到“明远”漏了姓氏“陈”），需要双向修剪或补全边界\n"
    "严格按 JSON Schema 返回单字母 v（A/B/C 之一）。"
)

_JUDGE_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "v": {"type": "string", "enum": ["A", "B", "C"]},
    },
    "required": ["v"],
}

_TRIM_SYSTEM_PROMPT = (
    "你是中文商业实体双向边界纠偏器。给定一个多抓了前后多余字、或漏抓了上下文紧邻前后字的候选词，"
    "请结合上下文提取其中最完整准确的核心敏感实体名称（公司全称/简称、完整人名或具体地址）。\n"
    "严格规则：\n"
    "1. 返回的 trimmed 必须是上下文或原候选词中逐字精确出现的连续子串（绝不编造），长度 2 至 36 字。\n"
    "2. 若原词多抓了动词/介词（如“委托星河科技”），去掉多余字返回“星河科技”；若原词漏抓了姓氏或公司前后缀（如上下文为“杭州星河科技有限公司”但原词只抓了“星河科技”），补全返回“杭州星河科技有限公司”。\n"
    "3. 仅输出 JSON：{\"trimmed\": \"纠偏后的完整核心实体\"}。"
)

_TRIM_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "trimmed": {"type": "string"},
    },
    "required": ["trimmed"],
}


def extract_calibrated_abc_probs(
    logprobs_entries: List[Dict[str, Any]],
) -> Optional[Dict[str, float]]:
    """Extract softmax-calibrated P(A), P(B), P(C) from the actual A/B/C decision token step."""
    if not logprobs_entries:
        return None

    # Only match the step where the emitted token ITSELF is A, B, or C (prevents hijacking by
    # a -20.0 logprob noise token on an earlier JSON brace/quote step!)
    for tok_info in logprobs_entries:
        tok_raw = str(tok_info.get("token", "")).strip().strip('"').strip("'").upper()
        if tok_raw not in ("A", "B", "C"):
            continue
        top_list = tok_info.get("top_logprobs") or []

        raw_lp: Dict[str, float] = {}
        for item in top_list:
            t = str(item.get("token", "")).strip().strip('"').strip("'").upper()
            if t in ("A", "B", "C"):
                lp = float(item.get("logprob", -99.0))
                raw_lp[t] = max(raw_lp.get(t, -999.0), lp)

        # Ensure the chosen token itself is included even if top_logprobs omitted it
        if tok_raw not in raw_lp:
            raw_lp[tok_raw] = float(tok_info.get("logprob", 0.0))

        if raw_lp:
            max_lp = max(raw_lp.values())
            exps = {k: math.exp(v - max_lp) for k, v in raw_lp.items()}
            total = sum(exps.values()) or 1.0
            return {
                "A": round(exps.get("A", 0.0) / total, 4),
                "B": round(exps.get("B", 0.0) / total, 4),
                "C": round(exps.get("C", 0.0) / total, 4),
            }

    return None


def _parse_verdict_letter(content: str) -> Optional[str]:
    cleaned = re.sub(r"<think>.*?</think>", "", content or "", flags=re.DOTALL).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            v = str(obj.get("v", "")).strip().upper()
            if v in ("A", "B", "C"):
                return v
    except json.JSONDecodeError:
        pass
    m = re.search(r'"v"\s*:\s*"([ABC])"', cleaned, flags=re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m2 = re.search(r"\b([ABC])\b", cleaned.upper())
    return m2.group(1) if m2 else None


def _parse_fixed_boundary(
    content: str, original: str, context: str = ""
) -> Tuple[Optional[str], Optional[str]]:
    """Parse and strictly validate bidirectional boundary fix (trim OR expand from verbatim context)."""
    cleaned = re.sub(r"<think>.*?</think>", "", content or "", flags=re.DOTALL).strip()
    candidate = ""
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            candidate = str(obj.get("trimmed", "")).strip()
    except json.JSONDecodeError:
        m = re.search(r'"trimmed"\s*:\s*"([^"]+)"', cleaned)
        if m:
            candidate = m.group(1).strip()

    if (
        len(candidate) < 2
        or len(candidate) > 36
        or candidate == original
        or re.fullmatch(r"[\d.,\s]+%?", candidate)
    ):
        return None, None

    # 1) Trim excess prefix/suffix: strict verbatim substring of original
    if len(candidate) < len(original) and candidate in original:
        return candidate, "trim"

    # 2) Expand missing prefix/suffix: must strictly contain original AND appear verbatim in context!
    if (
        len(candidate) > len(original)
        and original in candidate
        and context
        and candidate in context
    ):
        return candidate, "expand"

    return None, None


def _build_llama_cpp_chatml_prompt(system_prompt: str, user_prompt: str) -> str:
    """Explicit ChatML prompt with empty Qwen3 think block so llama-server /completion never stalls on thinking."""
    return (
        f"<|im_start|>system\n{system_prompt}<|im_end|>\n"
        f"<|im_start|>user\n{user_prompt}<|im_end|>\n"
        "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    )


class CalibratedJudge:
    """System-One style single-token calibrated probability judge for MaskDesk findings.

    Evaluates ambiguous L1_BUSINESS / L2_NER / L1_EXCEL_COL / L3_LLM findings using
    GBNF-constrained single-token logprobs, routing uncertain items to the top for
    human review while safely unchecking only high-confidence false positives.
    """

    def __init__(
        self,
        config: LLMAuditConfig,
        keep_threshold: float = 0.80,
        uncheck_threshold: float = 0.50,
        reject_threshold: float = 0.75,
        fix_threshold: float = 0.55,
    ) -> None:
        self.config = config
        self.keep_threshold = keep_threshold
        self.uncheck_threshold = uncheck_threshold
        self.reject_threshold = reject_threshold
        self.fix_threshold = fix_threshold

    def _query_abc(
        self, client: httpx.Client, term: str, category: str, context: str
    ) -> Tuple[Optional[str], Optional[Dict[str, float]]]:
        url = self.config.base_url.rstrip("/")
        ctx_short = (context or "（无上下文）")[:120]
        user_prompt = (
            f"候选词：{term}\n"
            f"初筛类别：{category}\n"
            f"上下文：{ctx_short}\n"
            "请裁决 v 为 A、B 或 C 之一。"
        )

        if self.config.provider == "llama_cpp":
            prompt = _build_llama_cpp_chatml_prompt(_JUDGE_SYSTEM_PROMPT, user_prompt)
            resp = client.post(
                f"{url}/completion",
                json={
                    "prompt": prompt,
                    "n_predict": 14,
                    "temperature": 0.0,
                    "n_probs": 10,
                    "cache_prompt": True,
                    "json_schema": _JUDGE_JSON_SCHEMA,
                },
            )
            resp.raise_for_status()
            data = resp.json()
            content = str(data.get("content", ""))
            letter = _parse_verdict_letter(content)
            probs = extract_calibrated_abc_probs(data.get("completion_probabilities") or [])
            return letter, probs

        if self.config.provider == "ollama":
            payload = {
                "model": self.config.model,
                "stream": False,
                "think": False,
                "format": _JUDGE_JSON_SCHEMA,
                "logprobs": True,
                "top_logprobs": 10,
                "options": {"num_predict": 14, "temperature": 0.0},
                "messages": [
                    {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            resp = client.post(f"{url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "")
            letter = _parse_verdict_letter(content)
            probs = extract_calibrated_abc_probs(data.get("logprobs") or [])
            return letter, probs

        # llama-server / LM Studio / Intranet OpenAI-compatible
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        endpoint = url if url.endswith("/chat/completions") else f"{url}/v1/chat/completions"

        payload_schema: Dict[str, Any] = {
            "model": self.config.model,
            "temperature": 0.0,
            "max_tokens": 14,
            "logprobs": True,
            "top_logprobs": 10,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "maskdesk_judge",
                    "strict": True,
                    "schema": _JUDGE_JSON_SCHEMA,
                },
            },
            "messages": [
                {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
        }
        # Disable Qwen3 thinking on llama.cpp / vLLM servers that support chat_template_kwargs
        payload_schema["chat_template_kwargs"] = {"enable_thinking": False}

        resp = client.post(endpoint, headers=headers, json=payload_schema)
        if resp.status_code in (400, 422):
            # Graceful fallback for OpenAI servers that reject json_schema or chat_template_kwargs
            payload_fallback = {
                "model": self.config.model,
                "temperature": 0.0,
                "max_tokens": 14,
                "logprobs": True,
                "top_logprobs": 10,
                "messages": [
                    {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            }
            resp = client.post(endpoint, headers=headers, json=payload_fallback)
        resp.raise_for_status()
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content", "")
        letter = _parse_verdict_letter(content)
        lp_obj = choice.get("logprobs") or {}
        lp_entries = lp_obj.get("content") if isinstance(lp_obj, dict) else []
        probs = extract_calibrated_abc_probs(lp_entries or [])
        return letter, probs

    def _fix_boundary(
        self, client: httpx.Client, term: str, category: str, context: str
    ) -> Tuple[Optional[str], Optional[str]]:
        url = self.config.base_url.rstrip("/")
        ctx_clean = (context or "")[:160]
        user_prompt = (
            f"原候选词：{term}\n"
            f"类别：{category}\n"
            f"上下文：{ctx_clean}\n"
            "请结合上下文返回修剪多余字或补全漏掉前后字后的完整核心实体 JSON。"
        )
        try:
            if self.config.provider == "llama_cpp":
                prompt = _build_llama_cpp_chatml_prompt(_TRIM_SYSTEM_PROMPT, user_prompt)
                resp = client.post(
                    f"{url}/completion",
                    json={
                        "prompt": prompt,
                        "n_predict": 48,
                        "temperature": 0.0,
                        "cache_prompt": True,
                        "json_schema": _TRIM_JSON_SCHEMA,
                    },
                )
                resp.raise_for_status()
                content = str(resp.json().get("content", ""))
                return _parse_fixed_boundary(content, term, ctx_clean)

            if self.config.provider == "ollama":
                resp = client.post(
                    f"{url}/api/chat",
                    json={
                        "model": self.config.model,
                        "stream": False,
                        "think": False,
                        "format": _TRIM_JSON_SCHEMA,
                        "options": {"num_predict": 48, "temperature": 0.0},
                        "messages": [
                            {"role": "system", "content": _TRIM_SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt},
                        ],
                    },
                )
                resp.raise_for_status()
                content = resp.json().get("message", {}).get("content", "")
                return _parse_fixed_boundary(content, term, ctx_clean)

            headers = {"Content-Type": "application/json"}
            if self.config.api_key:
                headers["Authorization"] = f"Bearer {self.config.api_key}"
            endpoint = url if url.endswith("/chat/completions") else f"{url}/v1/chat/completions"
            resp = client.post(
                endpoint,
                headers=headers,
                json={
                    "model": self.config.model,
                    "temperature": 0.0,
                    "max_tokens": 48,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {
                            "name": "maskdesk_trim",
                            "strict": True,
                            "schema": _TRIM_JSON_SCHEMA,
                        },
                    },
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [
                        {"role": "system", "content": _TRIM_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                },
            )
            if resp.status_code in (400, 422):
                resp = client.post(
                    endpoint,
                    headers=headers,
                    json={
                        "model": self.config.model,
                        "temperature": 0.0,
                        "max_tokens": 48,
                        "messages": [
                            {"role": "system", "content": _TRIM_SYSTEM_PROMPT},
                            {"role": "user", "content": user_prompt},
                        ],
                    },
                )
            resp.raise_for_status()
            content = (resp.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
            return _parse_fixed_boundary(content, term, ctx_clean)
        except Exception:
            return None, None

    def _evaluate_one(
        self, client: httpx.Client, finding: ScanFinding
    ) -> ScanFinding:
        updated = finding.model_copy(deep=True)
        if updated.source in _STRONG_DETERMINISTIC_SOURCES:
            updated.judge_verdict = JudgeVerdict.SKIPPED
            updated.judge_prob = 1.0
            updated.judge_reason = "强规则/自定义词库命中，免复判直接保留"
            return updated

        ctx = updated.sample_contexts[0] if updated.sample_contexts else ""
        try:
            letter, probs = self._query_abc(
                client, updated.canonical_text, updated.category.value, ctx
            )
        except Exception as exc:
            updated.judge_verdict = JudgeVerdict.UNCERTAIN
            updated.judge_prob = None
            updated.judge_reason = f"复判调用失败，保守保留勾选（{type(exc).__name__}）"
            updated.selected = True
            return updated

        # If server did not return logprobs, synthesize conservative probabilities from letter
        if probs is None:
            if letter == "A":
                probs = {"A": 0.90, "B": 0.05, "C": 0.05}
            elif letter == "B":
                # Without calibrated logprobs, do not auto-reject recklessly unless explicit B
                probs = {"A": 0.08, "B": 0.87, "C": 0.05}
            elif letter == "C":
                probs = {"A": 0.25, "B": 0.05, "C": 0.70}
            else:
                probs = {"A": 0.50, "B": 0.25, "C": 0.25}

        pa, pb, pc = probs["A"], probs["B"], probs["C"]
        # True calibrated sensitivity probability = P(A) + P(C) = 1 - P(B).
        # Using P(A)+P(C) prevents mis-rejecting dirty-boundary entities where mass splits between A and C!
        p_sens = round(min(1.0, max(0.0, pa + pc)), 4)
        sens_pct = int(round(p_sens * 100))
        fp_pct = int(round(pb * 100))

        # 1) High-confidence false positive (P(B) >= reject_threshold, default 0.75 i.e. P(sens) <= 25%)
        #    -> REJECT, auto-unchecked & folded into bottom recovery drawer (never deleted!)
        if pb >= self.reject_threshold:
            updated.judge_verdict = JudgeVerdict.REJECT
            updated.judge_prob = p_sens
            updated.judge_reason = f"AI 判为误报（误报概率 {fp_pct}%），已自动取消勾选"
            updated.selected = False
            return updated

        # 2) Bidirectional boundary fix (trim excess prefix/suffix OR expand missing prefix/suffix from context)
        if pc >= self.fix_threshold and pb < 0.25:
            fixed_text, fix_kind = self._fix_boundary(
                client, updated.canonical_text, updated.category.value, ctx
            )
            if fixed_text:
                orig = updated.canonical_text
                updated.text = fixed_text
                updated.canonical_text = fixed_text
                updated.judge_verdict = JudgeVerdict.FIXED
                updated.judge_prob = p_sens
                action_label = "已补全漏抓前后字" if fix_kind == "expand" else "已修剪多余前后字"
                updated.judge_reason = f"AI {action_label}（敏感概率 {sens_pct}%，原抓词：{orig}）"
                updated.selected = True
                return updated
            # Model returned the same boundary (already clean) or invalid edit:
            # If overall sensitivity is high (>= keep_threshold), promote cleanly to KEEP!
            if p_sens >= self.keep_threshold:
                updated.judge_verdict = JudgeVerdict.KEEP
                updated.judge_prob = p_sens
                updated.judge_reason = f"AI 确认真实敏感实体（敏感概率 {sens_pct}%）"
                updated.selected = True
                return updated
            updated.judge_verdict = JudgeVerdict.UNCERTAIN
            updated.judge_prob = p_sens
            updated.judge_reason = f"AI 怀疑抓词边界不完整（敏感概率 {sens_pct}%），请人工确认或行内改词"
            updated.selected = True
            return updated

        # 3) High-confidence real sensitive entity (P(sens) >= keep_threshold, default 0.80) -> KEEP
        if p_sens >= self.keep_threshold:
            updated.judge_verdict = JudgeVerdict.KEEP
            updated.judge_prob = p_sens
            updated.judge_reason = f"AI 确认真实敏感实体（敏感概率 {sens_pct}%）"
            updated.selected = True
            return updated

        # 4) Leaning false positive (1 - reject_threshold < P(sens) < uncheck_threshold, default 25%~50%):
        #    Auto-uncheck by default, but keep visible (NOT hidden in folded drawer) for a 1-second safety glance!
        if p_sens < self.uncheck_threshold:
            updated.judge_verdict = JudgeVerdict.UNCERTAIN
            updated.judge_prob = p_sens
            updated.judge_reason = (
                f"偏向误报（敏感概率 {sens_pct}%），已默认取消勾选；如系简称/内部代号可一键勾回"
            )
            updated.selected = False
            return updated

        # 5) Leaning sensitive gray zone (uncheck_threshold <= P(sens) < keep_threshold, default 50%~80%):
        #    Keep checked & pin to top for 1-second human review!
        updated.judge_verdict = JudgeVerdict.UNCERTAIN
        updated.judge_prob = p_sens
        updated.judge_reason = f"偏向敏感（敏感概率 {sens_pct}%），已置顶建议人工复核"
        updated.selected = True
        return updated

    def evaluate_findings(
        self,
        findings: List[ScanFinding],
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
        max_workers: int = 2,
    ) -> JudgeReport:
        t0 = time.perf_counter()
        total = len(findings)
        if total == 0:
            return JudgeReport(
                model=self.config.model,
                provider=self.config.provider,
                total_candidates=0,
                evaluated_count=0,
                skipped_strong_count=0,
                kept_count=0,
                uncertain_count=0,
                rejected_count=0,
                fixed_count=0,
                elapsed_ms=0,
                findings=[],
            )

        results: List[Optional[ScanFinding]] = [None] * total
        completed = 0

        # Separate skipped strong deterministic & L1+L2 dual-confirmed items (40-60% faster!)
        to_eval_indices: List[int] = []
        for idx, f in enumerate(findings):
            is_dual_confirmed = (
                f.source == DetectionSource.L1_BUSINESS
                and f.confidence >= 0.98
                and "L1+L2 双重确认" in (f.note or "")
            )
            if f.source in _STRONG_DETERMINISTIC_SOURCES or is_dual_confirmed:
                copy_f = f.model_copy(deep=True)
                copy_f.judge_verdict = JudgeVerdict.SKIPPED
                copy_f.judge_prob = 1.0
                copy_f.judge_reason = (
                    "L1+L2 双重确认高置信实体，免复判直接保留"
                    if is_dual_confirmed
                    else "强规则/自定义词库命中，免复判直接保留"
                )
                results[idx] = copy_f
            else:
                to_eval_indices.append(idx)

        eval_total = len(to_eval_indices)
        timeout = httpx.Timeout(connect=10.0, read=self.config.timeout_seconds, write=15.0, pool=15.0)
        done_evt = threading.Event()
        client = httpx.Client(timeout=timeout)

        def _watch_cancel() -> None:
            while not done_evt.is_set():
                if cancel_check and cancel_check():
                    try:
                        client.close()
                    except Exception:
                        pass
                    return
                done_evt.wait(0.15)

        if cancel_check is not None:
            threading.Thread(target=_watch_cancel, daemon=True).start()

        # llama_cpp server uses 1 KV-cache slot; running sequential maximizes cache_prompt prefix reuse!
        effective_workers = 1 if self.config.provider == "llama_cpp" else max_workers
        try:
            if effective_workers <= 1 or eval_total <= 2:
                for idx in to_eval_indices:
                    if cancel_check and cancel_check():
                        break
                    f = findings[idx]
                    results[idx] = self._evaluate_one(client, f)
                    completed += 1
                    if progress_cb:
                        progress_cb(completed, eval_total, f.canonical_text)
            else:
                def _run(i: int) -> Tuple[int, ScanFinding]:
                    if cancel_check and cancel_check():
                        return i, findings[i].model_copy(deep=True)
                    return i, self._evaluate_one(client, findings[i])

                with ThreadPoolExecutor(max_workers=min(max_workers, 2)) as pool:
                    for i, res_f in pool.map(_run, to_eval_indices):
                        if cancel_check and cancel_check():
                            break
                        results[i] = res_f
                        completed += 1
                        if progress_cb:
                            progress_cb(completed, eval_total, res_f.canonical_text)
        finally:
            done_evt.set()
            try:
                client.close()
            except Exception:
                pass

        # Fill any cancelled slots cleanly
        raw_out: List[ScanFinding] = [
            r if r is not None else findings[i].model_copy(deep=True)
            for i, r in enumerate(results)
        ]

        # Track how many items were fixed before dedup-merging into existing canonical entities
        fixed_before_merge = sum(1 for x in raw_out if x.judge_verdict == JudgeVerdict.FIXED)

        # Deduplicate in case a FIXED boundary trim now matches an existing canonical_text
        merged_map: Dict[str, ScanFinding] = {}
        ordered_out: List[ScanFinding] = []
        for item in raw_out:
            key = item.canonical_text
            if key not in merged_map:
                merged_map[key] = item
                ordered_out.append(item)
            else:
                existing = merged_map[key]
                existing.occurrences += item.occurrences
                if item.judge_verdict == JudgeVerdict.FIXED and item.judge_reason:
                    existing.judge_reason = (
                        f"{existing.judge_reason or ''}；{item.judge_reason}".lstrip("；")
                    )
                for ctx in item.sample_contexts:
                    if ctx not in existing.sample_contexts and len(existing.sample_contexts) < 5:
                        existing.sample_contexts.append(ctx)
                for sf in item.source_files:
                    if sf not in existing.source_files:
                        existing.source_files.append(sf)
                for al in item.aliases:
                    if al not in existing.aliases and al != existing.canonical_text:
                        existing.aliases.append(al)

        # Sort for UX: UNCERTAIN(checked) -> UNCERTAIN(unchecked, 25%-50%) -> FIXED -> KEEP/SKIPPED -> REJECT
        _verdict_rank = {
            JudgeVerdict.UNCERTAIN: 0,
            JudgeVerdict.FIXED: 1,
            JudgeVerdict.KEEP: 2,
            JudgeVerdict.SKIPPED: 3,
            None: 3,
            JudgeVerdict.REJECT: 4,
        }
        ordered_out.sort(
            key=lambda x: (
                _verdict_rank.get(x.judge_verdict, 3),
                0 if x.selected else 1,
                -x.occurrences,
            )
        )

        skipped_cnt = sum(1 for x in ordered_out if x.judge_verdict == JudgeVerdict.SKIPPED)
        kept_cnt = sum(1 for x in ordered_out if x.judge_verdict == JudgeVerdict.KEEP)
        uncertain_cnt = sum(1 for x in ordered_out if x.judge_verdict == JudgeVerdict.UNCERTAIN)
        rejected_cnt = sum(1 for x in ordered_out if x.judge_verdict == JudgeVerdict.REJECT)
        fixed_cnt = max(
            fixed_before_merge,
            sum(1 for x in ordered_out if x.judge_verdict == JudgeVerdict.FIXED),
        )

        return JudgeReport(
            model=self.config.model,
            provider=self.config.provider,
            total_candidates=len(ordered_out),
            evaluated_count=len(ordered_out) - skipped_cnt,
            skipped_strong_count=skipped_cnt,
            kept_count=kept_cnt,
            uncertain_count=uncertain_cnt,
            rejected_count=rejected_cnt,
            fixed_count=fixed_cnt,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            findings=ordered_out,
        )
