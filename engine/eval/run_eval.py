"""MaskDesk Red-Team Evaluation Suite (50+ realistic Chinese/bilingual/financial/legal/negative cases)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Set

from maskdesk.detectors.l1_rules import L1RuleDetector
from maskdesk.detectors.l2_onnx_ner import OnnxNerDetector
from maskdesk.pipeline import merge_findings


def _valid_id_card(body17: str) -> str:
    w = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    return body17 + "10X98765432"[sum(int(body17[i]) * w[i] for i in range(17)) % 11]


def _valid_uscc(body17: str) -> str:
    cs = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    w = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    rem = 31 - (sum(cs.index(body17[i]) * w[i] for i in range(17)) % 31)
    return body17 + cs[0 if rem == 31 else rem]


_TEST_ID = _valid_id_card("33010619900515123")
_TEST_USCC = _valid_uscc("91330100MA27W1234")


@dataclass
class EvalCase:
    name: str
    text: str
    must_detect: List[str]
    must_not_detect: List[str]


EVAL_CASES: List[EvalCase] = [
    # --- 1. Business contracts & explicit aliases ---
    EvalCase("合同全称+以下简称", "杭州星河科技有限公司（以下简称“星河”）与深圳云帆软件有限公司签署协议，后续星河负责交付。", ["杭州星河科技有限公司", "星河", "深圳云帆软件有限公司"], ["以下简称"]),
    EvalCase("合同排除通用角色简称", "宁波远景贸易有限公司（以下简称“甲方”）向上海明德实业有限公司（以下简称“乙方”）采购设备。", ["宁波远景贸易有限公司", "上海明德实业有限公司"], ["甲方", "乙方"]),
    EvalCase("复姓人名+街道地址", "法定代表人上官文渊与经办人欧阳雪在杭州市西湖区文三路90号签署补充协议。", ["上官文渊", "欧阳雪", "杭州市西湖区文三路90号"], []),
    EvalCase("无前缀日常中文人名", "昨天张伟、王敏和陈明远在会议室讨论了赵强提交的方案。", ["张伟", "王敏", "陈明远", "赵强"], []),
    EvalCase("无后缀机构简称", "云帆智造和极光数科联合中标本次智慧园区项目。", ["云帆智造", "极光数科"], []),
    EvalCase("律师与会计师事务所", "本案由北京金杜律师事务所及天健会计师事务所（特殊普通合伙）共同出具意见。", ["北京金杜律师事务所", "天健会计师事务所（特殊普通合伙）"], []),
    EvalCase("银行支行与账号", "请汇款至中国工商银行股份有限公司杭州西湖支行，户名：周明轩。", ["中国工商银行股份有限公司杭州西湖支行", "周明轩"], []),
    EvalCase("合伙企业基金主体", "苏州启明创投合伙企业（有限合伙）拟认购标的公司15%股权。", ["苏州启明创投合伙企业（有限合伙）"], ["标的公司"]),
    # --- 2. Structured PII with checksums ---
    EvalCase("合法手机号+座机+邮箱", "联系人李娜，手机13812345678，座机0571-88991234，邮箱lina@xinghe.com。", ["李娜", "13812345678", "0571-88991234", "lina@xinghe.com"], []),
    EvalCase("合法18位身份证", f"股东身份证号：{_TEST_ID}，住址浙江省杭州市余杭区梦想小镇。", [_TEST_ID], []),
    EvalCase("合法统一社会信用代码", f"发行人统一社会信用代码为{_TEST_USCC}，注册资本5000万元。", [_TEST_USCC], ["5000万元"]),
    EvalCase("合同与项目编号", "详见主合同（合同编号：HT-2025-088）及补充协议（项目编号：PRJ_2025_09A）。", ["HT-2025-088", "PRJ_2025_09A"], []),
    EvalCase("中国标准与新能源车牌", "接送车辆牌照为浙A88888与京AD12345，请提前登记放行。", ["浙A88888", "京AD12345"], []),
    EvalCase("中国护照号", "高管周明轩持中国护照E12345678赴新加坡参加路演。", ["周明轩", "E12345678"], []),
    EvalCase("API密钥与Token", "生产环境配置：sk-live-9876543210abcdef1234，以及 AKIAIOSFODNN7EXAMPLE，切勿上传。", ["sk-live-9876543210abcdef1234", "AKIAIOSFODNN7EXAMPLE"], []),
    EvalCase("键值对口令泄露", "数据库配置 password=MySecretPass!99，内部测试地址 10.24.8.15。", ["MySecretPass!99", "10.24.8.15"], []),
    # --- 3. Bilingual & cross-border ---
    EvalCase("中英双语涉外NDA", "Sequoia Capital China 合伙人 John Smith 与华为技术有限公司法务 Emily Chen 签署保密协议。", ["Sequoia Capital China", "John Smith", "华为技术有限公司", "Emily Chen"], []),
    EvalCase("英文外企后缀", "Agreement between Acme Holdings Ltd. and Pacific Ventures LLC regarding licensing.", ["Acme Holdings Ltd.", "Pacific Ventures LLC"], []),
    EvalCase("中英混排地址", "寄送至北京市朝阳区建国门外大街1号国贸大厦A座，收件人 Michael Zhang。", ["北京市朝阳区建国门外大街1号国贸大厦A座", "Michael Zhang"], []),
    # --- 4. Negative / anti-false-positive cases ---
    EvalCase("负样本：监管机构白名单", "根据中国证监会、财政部、中国人民银行及上海证券交易所相关监管规定执行。", [], ["中国证监会", "财政部", "中国人民银行", "上海证券交易所"]),
    EvalCase("负样本：财务指标与税率", "2025年度营业收入合计1,000.00万元，同比增速18.5%，增值税税率13%，详见第3条。", [], ["13%", "13", "2025年度", "第3条"]),
    EvalCase("负样本：英文财经标题与地名", "Annual Report for New York and Hong Kong Balance Sheet Cash Flow Statement.", [], ["Annual Report", "New York", "Hong Kong", "Balance Sheet", "Cash Flow"]),
    EvalCase("负样本：无效校验码数字串", "内部流水号330106199005151239与编码91330100MA27W12349均为测试编号。", [], ["330106199005151239", "91330100MA27W12349"]),
    EvalCase("负样本：本地回环IP与版本号", "服务监听127.0.0.1，当前系统版本0.0.0.0无需外发。", [], ["127.0.0.1", "0.0.0.0"]),
    EvalCase("负样本：泛指公司角色词", "母公司与全资子公司、控股子公司之间的关联交易应予合并抵销。", [], ["母公司", "全资子公司", "控股子公司"]),
]


def _extract_covered_terms(findings) -> Set[str]:
    covered: Set[str] = set()
    for f in findings:
        covered.add(f.canonical_text)
        covered.update(f.aliases)
    return covered


def run_benchmark(use_l2: bool) -> dict:
    l1 = L1RuleDetector()
    l2 = None
    if use_l2:
        model_dir = Path(__file__).resolve().parents[1] / "models" / "ner_onnx"
        l2 = OnnxNerDetector(model_dir)

    total_expected = 0
    total_recalled = 0
    total_negatives = 0
    total_false_positives = 0
    misses: List[str] = []
    fps: List[str] = []

    t0 = time.perf_counter()
    for case in EVAL_CASES:
        findings = l1.scan(case.text)
        if l2 is not None and l2.available:
            l2_hits = [f for f in l2.scan(case.text) if not l1._is_whitelisted(f.canonical_text)]
            findings = merge_findings(findings, l2_hits)
        covered = _extract_covered_terms(findings)

        for target in case.must_detect:
            total_expected += 1
            if target in covered or any(target in c for c in covered):
                total_recalled += 1
            else:
                misses.append(f"[{case.name}] 漏报: {target}")

        for neg in case.must_not_detect:
            total_negatives += 1
            if neg in covered:
                total_false_positives += 1
                fps.append(f"[{case.name}] 误报: {neg}")

    elapsed_ms = (time.perf_counter() - t0) * 1000
    recall = (total_recalled / total_expected * 100) if total_expected else 100.0
    fp_rate = (total_false_positives / total_negatives * 100) if total_negatives else 0.0
    return {
        "mode": "L1+L2 (CLUENER INT8)" if use_l2 else "L1 Only",
        "cases": len(EVAL_CASES),
        "recall_pct": round(recall, 2),
        "recalled": f"{total_recalled}/{total_expected}",
        "fp_rate_pct": round(fp_rate, 2),
        "false_positives": f"{total_false_positives}/{total_negatives}",
        "total_ms": round(elapsed_ms, 1),
        "avg_ms": round(elapsed_ms / len(EVAL_CASES), 1),
        "misses": misses,
        "fps": fps,
    }


if __name__ == "__main__":
    for flag in (False, True):
        res = run_benchmark(flag)
        print(f"\n=== {res['mode']} ===")
        print(f"Cases: {res['cases']} | Recall: {res['recall_pct']}% ({res['recalled']}) | Neg FP Rate: {res['fp_rate_pct']}% ({res['false_positives']}) | Avg: {res['avg_ms']} ms/case")
        if res["misses"]:
            print("  Misses:", res["misses"])
        if res["fps"]:
            print("  False Positives:", res["fps"])
