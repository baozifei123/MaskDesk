from __future__ import annotations

import re
import uuid
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from maskdesk.models import (
    CustomTerm,
    DetectionSource,
    EntityCategory,
    ScanFinding,
)

# Public regulators / institutions that should NOT be flagged as private entities by default.
DEFAULT_PUBLIC_WHITELIST: Set[str] = {
    "中国证监会",
    "中国证券监督管理委员会",
    "证监会",
    "财政部",
    "中华人民共和国财政部",
    "中国人民银行",
    "国家税务总局",
    "国家市场监督管理总局",
    "国家金融监督管理总局",
    "中国银保监会",
    "上海证券交易所",
    "深圳证券交易所",
    "北京证券交易所",
    "全国中小企业股份转让系统",
    "全国中小企业股份转让系统有限责任公司",
    "国务院",
    "国家发展和改革委员会",
    "国家发改委",
    "商务部",
    "工业和信息化部",
    "工信部",
    "最高人民法院",
    "最高人民检察院",
    "国家外汇管理局",
    "中国注册会计师协会",
    "中注协",
    "证券业协会",
    "中国证券业协会",
    "中国证券登记结算有限责任公司",
    "中国结算",
}

_GENERIC_COMPANY_STOPWORDS: Set[str] = {
    "有限公司",
    "有限责任公司",
    "股份有限公司",
    "集团有限公司",
    "合伙企业",
    "会计师事务所",
    "律师事务所",
    "本公司",
    "贵公司",
    "母公司",
    "子公司",
    "分公司",
    "全资子公司",
    "控股子公司",
    "参股公司",
    "标的公司",
    "目标公司",
    "上市公司",
    "拟上市公司",
    "发行人公司",
    "关联公司",
    "项目公司",
    "境外公司",
    "境内公司",
    "甲方公司",
    "乙方公司",
}

_GENERIC_ALIAS_STOPWORDS: Set[str] = {
    "科技",
    "信息",
    "技术",
    "网络",
    "电子",
    "智能",
    "数据",
    "软件",
    "投资",
    "控股",
    "集团",
    "实业",
    "发展",
    "管理",
    "咨询",
    "贸易",
    "商贸",
    "物流",
    "建设",
    "工程",
    "能源",
    "医药",
    "生物",
    "材料",
    "制造",
    "金融",
    "资本",
    "资产",
    "银行",
    "证券",
    "基金",
    "中国",
    "北京",
    "上海",
    "深圳",
    "广州",
    "杭州",
    "苏州",
    "南京",
    "成都",
    "武汉",
    "天津",
    "重庆",
    "浙江",
    "江苏",
    "广东",
    "山东",
    "四川",
    "福建",
    "湖南",
    "湖北",
    "河南",
    "河北",
    "安徽",
    "陕西",
    "公司",
    "企业",
    "中心",
    "研究所",
    "研究院",
    "事务所",
}

_REGION_PREFIXES: Tuple[str, ...] = (
    "中国",
    "北京市", "上海市", "天津市", "重庆市",
    "北京", "上海", "天津", "重庆",
    "浙江省", "江苏省", "广东省", "山东省", "四川省", "福建省", "湖北省", "湖南省",
    "河南省", "河北省", "安徽省", "陕西省", "辽宁省", "吉林省", "黑龙江省", "江西省",
    "山西省", "云南省", "贵州省", "海南省", "甘肃省", "青海省", "广西", "内蒙古", "新疆", "宁夏", "西藏",
    "浙江", "江苏", "广东", "山东", "四川", "福建", "湖北", "湖南",
    "河南", "河北", "安徽", "陕西", "辽宁", "吉林", "黑龙江", "江西",
    "杭州市", "深圳市", "广州市", "苏州市", "南京市", "成都市", "武汉市", "宁波市",
    "无锡市", "青岛市", "厦门市", "长沙市", "郑州市", "合肥市", "福州市", "济南市",
    "西安市", "大连市", "珠海市", "东莞市", "佛山市", "温州市", "绍兴市", "嘉兴市",
    "杭州", "深圳", "广州", "苏州", "南京", "成都", "武汉", "宁波",
    "无锡", "青岛", "厦门", "长沙", "郑州", "合肥", "福州", "济南",
    "西安", "大连", "珠海", "东莞", "佛山", "温州", "绍兴", "嘉兴",
)

_COMPANY_SUFFIX_PATTERN = (
    r"(?:会计师事务所(?:（特殊普通合伙）|\(特殊普通合伙\))?"
    r"|律师事务所(?:（特殊普通合伙）|\(特殊普通合伙\))?"
    r"|合伙企业(?:（有限合伙）|\(有限合伙\)|（普通合伙）|\(普通合伙\))?"
    r"|资产评估有限公司|证券股份有限公司|银行股份有限公司"
    r"|有限责任公司|股份有限公司|集团有限公司|控股有限公司|有限公司"
    r"|分行|支行|研究院)"
)

_COMPANY_RE = re.compile(
    rf"([一-鿿A-Za-z0-9·（）()]{{2,36}}?{_COMPANY_SUFFIX_PATTERN})"
)

_LEADING_NOISE_RE = re.compile(
    r"^(?:请帮我|请帮忙|帮我|帮忙|请你|请|麻烦|继续|再次|重新|"
    r"分析|审阅|审查|审核|核查|核对|检查|查询|检索|总结|概括|归纳|对比|比较|翻译|润色|改写|评估|"
    r"撰写|起草|编写|整理|提取|梳理|阅读|查看|看看|介绍|解释|说明|回答|处理|脱敏|还原|"
    r"根据|按照|依据|关于|对于|鉴于|针对|通过|经过|以及|并且|或者|但是|同时|其中|包括|涉及|属于|作为|"
    r"代表|委托|授权|指定|确认|同意|决定|要求|通知|告知|提交|支付|转入|汇入|签订|签署|收到|取得|收购|投资|"
    r"控股|参股|关联方|主要客户|核心客户|第一大客户|客户|供应商|甲方|乙方|丙方|丁方|发行人|标的公司|目标公司|"
    r"母公司|子公司|交易对手|受让方|转让方|出让方|担保方|借款人|贷款人|承租方|出租方|买方|卖方|收款方|付款方|"
    r"系|为|由|向|与|和|及|对|将|把|被|在|于|从|自|至|到|给|替|帮|让|叫|令|使|即|是|的|了|（|\(|：|:|\s)+"
)

# Common Chinese surnames for high-precision role-triggered person detection in L1
_COMMON_SURNAMES = (
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
    "戚谢邹喻柏水窦章云苏潘葛奚范彭郎鲁韦昌马苗凤花方俞任袁柳酆鲍史唐"
    "费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于时傅皮卞齐康伍余元卜顾孟平黄"
    "和穆萧尹姚邵湛汪祁毛禹狄米贝明臧计伏成戴谈宋茅庞熊纪舒屈项祝董梁"
    "杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍"
    "虞万支柯昝管卢莫经房裘缪干解应宗丁宣贲邓郁单杭洪包诸左石崔吉钮龚"
    "程嵇邢滑裴陆荣翁荀羊於惠甄曲家封芮羿储靳汲邴糜松井段富巫乌焦巴弓"
    "牧隗山谷车侯宓蓬全郗班仰秋仲伊宫宁仇栾暴甘钭厉戎祖武符刘景詹束龙"
    "叶幸司韶郜黎蓟薄印宿白怀蒲邰从鄂索咸籍赖卓蔺屠蒙池乔阴郁胥能苍双"
    "闻莘党翟谭贡劳逄姬申扶堵冉宰郦雍却璩桑桂濮牛寿通边扈燕冀郏浦尚农"
    "温别庄晏柴瞿阎充慕连茹习宦艾鱼容向古易慎戈廖庾终暨居衡步都耿满弘"
    "匡国文寇广禄阙东欧殳沃利蔚越夔隆师巩厍聂晁勾敖融冷辛阚那简饶空曾"
    "沙乜养鞠须丰巢关蒯相查后荆红游竺权逯盖益桓公欧阳司马东方上官诸葛"
)

_PERSON_ROLE_RE = re.compile(
    r"(?:法定代表人|实际控制人|实控人|董事长|总经理|副总经理|财务总监|董事会秘书|"
    r"联系人|经办人|签字人|项目负责人|签字会计师|签字律师|审计师|项目合伙人|"
    r"甲方代表|乙方代表|收款人|户名|自然人股东|股东|董事|监事|负责人)"
    r"[\s:：为系是]{0,3}"
    rf"([{_COMMON_SURNAMES}][一-鿿]{{1,2}})"
    r"(?![一-鿿])"
)

_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d{9})(?!\d)")
_PHONE_FORMATTED_RE = re.compile(r"(?<!\d)(1[3-9]\d[\s\-]\d{4}[\s\-]\d{4})(?!\d)")
_LANDLINE_RE = re.compile(r"(?<!\d)(0\d{2,3}-\d{7,8})(?!\d)")
_ID_CARD_RE = re.compile(r"(?<![0-9A-Za-z])([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?![0-9A-Za-z])")
_CREDIT_CODE_RE = re.compile(r"(?<![0-9A-Za-z])([0-9A-HJ-NPQRTUWXY]{2}\d{6}[0-9A-HJ-NPQRTUWXY]{10})(?![0-9A-Za-z])")
_BANK_CARD_RE = re.compile(r"(?<!\d)((?:62|4\d|5[1-5]|3[47]|9\d)\d{14,17})(?!\d)")
_BANK_CARD_FORMATTED_RE = re.compile(
    r"(?<!\d)((?:62|4\d|5[1-5]|3[47]|9\d)\d{2}(?:[\s\-]\d{4}){3}(?:[\s\-]\d{1,3})?)(?!\d)"
)
_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})(?![A-Za-z0-9._%+-])")
_IP_RE = re.compile(r"(?<!\d)((?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d))(?!\d)")
_CONTRACT_NO_RE = re.compile(
    r"(?:合同编号|协议编号|项目编号|函证编号|保单号|订单号)[\s:：为]{1,3}([A-Za-z0-9][A-Za-z0-9\-_/]{4,28})"
)

# Chinese vehicle license plates (7-char standard + 8-char new energy)
_LICENSE_PLATE_RE = re.compile(
    r"(?<![A-Za-z0-9])([京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-HJ-NP-Z][·•\-]?(?:[DF][A-HJ-NP-Z0-9]\d{4}|\d{5}[DF]|[A-HJ-NP-Z0-9]{4}[A-HJ-NP-Z0-9挂学警港澳]))(?![A-Za-z0-9])"
)

# Chinese passports (E/G/D/S/P + 8 digits, or EA/EB/PE... + 7 digits)
_PASSPORT_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:[EGDSP]\d{8}|(?:EA|EB|EC|ED|EE|PE|SE|DE)\d{7}))(?![A-Za-z0-9])"
)

# API keys, cloud secrets, private tokens
_SECRET_RE = re.compile(
    r"(?<![A-Za-z0-9_\-])((?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_\-]{20,}|xox[baprs]-[A-Za-z0-9\-]{16,}))(?![A-Za-z0-9_\-])"
)
_KV_SECRET_RE = re.compile(
    r"(?:api[_\-\s]?key|access[_\-\s]?token|secret[_\-\s]?key|password|passwd|密钥|口令)[\s:=：为]{1,3}[\"']?([A-Za-z0-9_\-\.!@#$%^&*]{8,64})[\"']?",
    re.IGNORECASE,
)

# Foreign / English corporate entities (e.g. "Sequoia Capital China", "Acme Holdings Ltd.", "Nova Semiconductor Co., Ltd.")
_EN_COMPANY_RE = re.compile(
    r"(?<![A-Za-z])([A-Z][A-Za-z0-9&.\-]*(?:\s+[A-Z][A-Za-z0-9&.\-]*){0,5}\s+"
    r"(?:Co\.,?\s*Ltd\.?|Co\.,?\s*Limited|Pte\.?\s*Ltd\.?|Inc\.?|Ltd\.?|LLC|L\.L\.C\.|Corp\.?|Corporation|"
    r"Limited|Holdings|Capital(?:\s+(?:China|Partners|Group))?|Partners|Ventures|Technologies|"
    r"Semiconductor|Microelectronics|Pharmaceuticals|Pharma|Consulting|Advisors|Associates|"
    r"Asset\s+Management|Securities|Group|GmbH|PLC|LLP))(?![A-Za-z0-9])"
)

# Common English full names (2 capitalized words) with strict stopword filter against document headings/places
_EN_PERSON_RE = re.compile(r"(?<![A-Za-z])([A-Z][a-z]{1,14}\s+[A-Z][a-z]{1,14})(?![A-Za-z])")
_EN_NON_PERSON_PHRASES: Set[str] = {
    "New York", "Hong Kong", "United States", "United Kingdom", "San Francisco", "Los Angeles",
    "Silicon Valley", "Wall Street", "European Union", "Mainland China", "North America",
    "South Korea", "New Zealand", "Annual Report", "Financial Statement", "Balance Sheet",
    "Income Statement", "Cash Flow", "Net Income", "Total Assets", "Operating Income",
    "Gross Profit", "Share Capital", "Board Meeting", "Audit Report", "Legal Opinion",
    "Due Diligence", "Non Disclosure", "Privacy Policy", "Terms Conditions", "Service Agreement",
    "Master Agreement", "Purchase Order", "Credit Card", "Bank Account", "Phone Number",
    "Email Address", "Date Birth", "Microsoft Word", "Microsoft Excel", "Google Drive",
    "Open Source", "Machine Learning", "Artificial Intelligence", "Deep Learning",
    "Data Privacy", "Risk Assessment", "Internal Control", "Supply Chain", "Real Estate",
    "Private Equity", "Venture Capital", "Initial Public", "Stock Exchange", "Central Bank",
    "Supreme Court", "Ministry Finance", "Tax Bureau", "Slide Title", "Page Number",
}

_EXPLICIT_ALIAS_RE = re.compile(
    r"([一-鿿A-Za-z0-9·（）()]{4,36}?" + _COMPANY_SUFFIX_PATTERN + r")"
    r"\s*[（(]?\s*(?:以下)?(?:简|统)?称(?:为)?\s*[“\"「『《【]?\s*([一-鿿A-Za-z0-9]{2,12})\s*[”\"」』》】]?"
)

_GENERIC_DEFINED_ALIASES: Set[str] = {
    "甲方", "乙方", "丙方", "丁方", "戊方", "公司", "本公司", "发行人", "标的公司", "目标公司",
    "母公司", "子公司", "买方", "卖方", "出让方", "受让方", "转让方", "借款人", "贷款人",
    "担保方", "担保人", "保证人", "出租方", "承租方", "委托方", "受托方", "发包方", "承包方",
    "原告", "被告", "申请人", "被申请人", "上诉人", "被上诉人", "第三人", "客户", "供应商",
}


def is_valid_cn_id_card(code: str) -> bool:
    code = code.upper()
    if len(code) != 18 or not code[:17].isdigit():
        return False
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check_map = "10X98765432"
    total = sum(int(code[i]) * weights[i] for i in range(17))
    return check_map[total % 11] == code[17]


def is_valid_credit_code(code: str) -> bool:
    code = code.upper()
    if len(code) != 18:
        return False
    charset = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    try:
        total = sum(charset.index(code[i]) * weights[i] for i in range(17))
    except ValueError:
        return False
    rem = 31 - (total % 31)
    if rem == 31:
        rem = 0
    return charset[rem] == code[17]


def is_valid_luhn(digits: str) -> bool:
    if not digits.isdigit() or not (16 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


_INTERNAL_SPLIT_RE = re.compile(
    r"(?:代表|委托|授权|指定|收购|投资|控股|参股|签订|签署|支付|转入|汇入|通知|告知|提交|系|为|由|向|与|和|及|对|在|于|从|到|给)"
)


def _clean_company_candidate(raw: str) -> str:
    s = raw.strip()
    # Balance unmatched leading/trailing parentheses
    if s.startswith(("（", "(")) and not s.endswith(("）", ")")):
        s = s[1:]
    prev = None
    while prev != s:
        prev = s
        s = _LEADING_NOISE_RE.sub("", s).strip()
        # Trim anything before an internal verb/preposition boundary (e.g. "林知行代表杭州星河科技有限公司")
        for m in _INTERNAL_SPLIT_RE.finditer(s):
            rest = s[m.end() :].strip()
            if len(rest) >= 4 and m.start() <= 8:
                s = rest
                break
    return s


def generate_company_short_candidates(full_name: str) -> List[str]:
    """Generate plausible Chinese short names / aliases for a full company name."""
    s = full_name.strip()
    # Remove parenthetical partnership suffix first
    s = re.sub(r"[（(](?:有限合伙|普通合伙|特殊普通合伙|中国|上海|北京|深圳|杭州)[）)]", "", s)
    # Strip trailing legal entity suffixes
    core = re.sub(
        r"(?:会计师事务所|律师事务所|合伙企业|资产评估有限公司|证券股份有限公司|银行股份有限公司|"
        r"有限责任公司|股份有限公司|集团有限公司|控股有限公司|有限公司|分行|支行|研究院)$",
        "",
        s,
    ).strip()

    candidates: List[str] = []
    # Strip leading region prefix
    no_region = core
    for region in _REGION_PREFIXES:
        if no_region.startswith(region) and len(no_region) - len(region) >= 2:
            no_region = no_region[len(region) :]
            break

    def _add(cand: str) -> None:
        cand = cand.strip()
        if (
            len(cand) >= 2
            and cand != full_name
            and cand not in _GENERIC_ALIAS_STOPWORDS
            and cand not in _GENERIC_COMPANY_STOPWORDS
            and cand not in candidates
        ):
            candidates.append(cand)

    # e.g. 杭州星河科技有限公司 -> core="杭州星河科技", no_region="星河科技"
    _add(no_region)
    _add(core)

    # Strip common industry descriptor from no_region to get brand root (e.g. 星河科技 -> 星河)
    industry_trimmed = re.sub(
        r"(?:信息技术|信息科技|网络科技|智能科技|电子科技|生物医药|新材料|供应链|科技|信息|软件|网络|电子|智能|数据|实业|控股|集团|投资|发展|商贸|贸易|咨询|管理|工程|建设|能源|医药|生物|材料|制造|资本|资产|银行|证券)$",
        "",
        no_region,
    ).strip()
    if len(industry_trimmed) >= 2:
        _add(industry_trimmed)
        # Brand + 集团/公司/科技 variant if present in original
        if "集团" in full_name:
            _add(f"{industry_trimmed}集团")
        if "银行" in full_name:
            _add(f"{industry_trimmed}银行")

    # Sort longest first
    candidates.sort(key=len, reverse=True)
    return candidates


def _extract_snippet(text: str, start: int, end: int, radius: int = 18) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    snippet = text[left:right].replace("\n", " ").strip()
    if left > 0:
        snippet = "…" + snippet
    if right < len(text):
        snippet = snippet + "…"
    return snippet


class L1RuleDetector:
    """Deterministic L1 detector: validated PII regex, business entities, custom dictionary, alias clustering."""

    def __init__(
        self,
        custom_terms: Optional[Sequence[CustomTerm]] = None,
        whitelist: Optional[Iterable[str]] = None,
        use_default_public_whitelist: bool = True,
    ) -> None:
        self.custom_terms: List[CustomTerm] = list(custom_terms or [])
        self.whitelist: Set[str] = set(DEFAULT_PUBLIC_WHITELIST) if use_default_public_whitelist else set()
        if whitelist:
            self.whitelist.update(w.strip() for w in whitelist if w.strip())
        # Custom terms explicitly override the public whitelist
        self._custom_override: Set[str] = set()
        for t in self.custom_terms:
            self._custom_override.add(t.text)
            self._custom_override.update(t.aliases)

    def _is_whitelisted(self, term: str) -> bool:
        return term in self.whitelist and term not in self._custom_override

    def scan(self, text: str) -> List[ScanFinding]:
        if not text:
            return []

        # Map canonical_text -> aggregation bucket
        buckets: Dict[str, dict] = {}

        def _record(
            term: str,
            category: EntityCategory,
            source: DetectionSource,
            confidence: float,
            start: int,
            end: int,
            canonical: Optional[str] = None,
            aliases: Optional[List[str]] = None,
        ) -> None:
            term = term.strip()
            if not term or self._is_whitelisted(term):
                return
            canon = (canonical or term).strip()
            if canon not in buckets:
                buckets[canon] = {
                    "text": canon,
                    "canonical_text": canon,
                    "category": category,
                    "source": source,
                    "confidence": confidence,
                    "occurrences": 0,
                    "contexts": [],
                    "aliases": set(aliases or []),
                }
            b = buckets[canon]
            b["occurrences"] += 1
            if confidence > b["confidence"]:
                b["confidence"] = confidence
                b["source"] = source
            if term != canon:
                b["aliases"].add(term)
            if aliases:
                b["aliases"].update(a for a in aliases if a and a != canon)
            if len(b["contexts"]) < 3:
                b["contexts"].append(_extract_snippet(text, start, end))

        # 1. Project custom dictionary (highest priority)
        for ct in self.custom_terms:
            all_forms = [ct.text, *ct.aliases]
            for form in sorted(set(all_forms), key=len, reverse=True):
                if not form:
                    continue
                for m in re.finditer(re.escape(form), text):
                    _record(
                        term=form,
                        category=ct.category,
                        source=DetectionSource.L1_DICTIONARY,
                        confidence=1.0,
                        start=m.start(),
                        end=m.end(),
                        canonical=ct.text,
                        aliases=ct.aliases,
                    )

        # 2. Strong format regexes (with checksums)
        for m in _ID_CARD_RE.finditer(text):
            val = m.group(1)
            if is_valid_cn_id_card(val):
                _record(val, EntityCategory.ID_CARD, DetectionSource.L1_REGEX, 0.99, m.start(1), m.end(1))

        for m in _CREDIT_CODE_RE.finditer(text):
            val = m.group(1)
            if is_valid_credit_code(val):
                _record(val, EntityCategory.CREDIT_CODE, DetectionSource.L1_REGEX, 0.99, m.start(1), m.end(1))

        for m in _BANK_CARD_RE.finditer(text):
            val = m.group(1)
            if is_valid_luhn(val):
                _record(val, EntityCategory.BANK_CARD, DetectionSource.L1_REGEX, 0.96, m.start(1), m.end(1))

        for m in _BANK_CARD_FORMATTED_RE.finditer(text):
            raw_card = m.group(1)
            digits = re.sub(r"[\s\-]", "", raw_card)
            if is_valid_luhn(digits):
                _record(raw_card, EntityCategory.BANK_CARD, DetectionSource.L1_REGEX, 0.96, m.start(1), m.end(1))

        for m in _PHONE_RE.finditer(text):
            _record(m.group(1), EntityCategory.PHONE, DetectionSource.L1_REGEX, 0.97, m.start(1), m.end(1))

        for m in _PHONE_FORMATTED_RE.finditer(text):
            _record(m.group(1), EntityCategory.PHONE, DetectionSource.L1_REGEX, 0.96, m.start(1), m.end(1))

        for m in _LANDLINE_RE.finditer(text):
            _record(m.group(1), EntityCategory.PHONE, DetectionSource.L1_REGEX, 0.92, m.start(1), m.end(1))

        for m in _EMAIL_RE.finditer(text):
            _record(m.group(1), EntityCategory.EMAIL, DetectionSource.L1_REGEX, 0.98, m.start(1), m.end(1))

        for m in _IP_RE.finditer(text):
            val = m.group(1)
            # Ignore obvious version-like 0.0.0.0 or 127.0.0.1
            if val not in ("0.0.0.0", "127.0.0.1", "255.255.255.255"):
                _record(val, EntityCategory.IP_ADDR, DetectionSource.L1_REGEX, 0.90, m.start(1), m.end(1))

        for m in _CONTRACT_NO_RE.finditer(text):
            _record(m.group(1), EntityCategory.CONTRACT_NO, DetectionSource.L1_REGEX, 0.93, m.start(1), m.end(1))

        for m in _LICENSE_PLATE_RE.finditer(text):
            _record(m.group(1), EntityCategory.LICENSE_PLATE, DetectionSource.L1_REGEX, 0.96, m.start(1), m.end(1))

        for m in _PASSPORT_RE.finditer(text):
            _record(m.group(1), EntityCategory.PASSPORT, DetectionSource.L1_REGEX, 0.94, m.start(1), m.end(1))

        for m in _SECRET_RE.finditer(text):
            _record(m.group(1), EntityCategory.SECRET, DetectionSource.L1_REGEX, 0.98, m.start(1), m.end(1))

        for m in _KV_SECRET_RE.finditer(text):
            val = m.group(1)
            if not val.isdigit() and len(val) >= 8:
                _record(val, EntityCategory.SECRET, DetectionSource.L1_REGEX, 0.92, m.start(1), m.end(1))

        # English / foreign companies (e.g. Sequoia Capital China, Acme Holdings Ltd.)
        en_companies: List[str] = []
        for m in _EN_COMPANY_RE.finditer(text):
            val = m.group(1).strip()
            if len(val) >= 5 and not self._is_whitelisted(val):
                _record(val, EntityCategory.COMPANY, DetectionSource.L1_BUSINESS, 0.92, m.start(1), m.end(1))
                en_companies.append(val)

        # English full names (2 capitalized words, excluding headings/places/already-matched English companies)
        for m in _EN_PERSON_RE.finditer(text):
            val = m.group(1).strip()
            if val in _EN_NON_PERSON_PHRASES or self._is_whitelisted(val):
                continue
            if any(val in ec for ec in en_companies):
                continue
            _record(val, EntityCategory.PERSON, DetectionSource.L1_BUSINESS, 0.85, m.start(1), m.end(1))

        # 3. Business entities (company full names)
        detected_companies: List[str] = []
        for m in _COMPANY_RE.finditer(text):
            raw = m.group(1)
            cleaned = _clean_company_candidate(raw)
            if len(cleaned) < 4 or cleaned in _GENERIC_COMPANY_STOPWORDS:
                continue
            if self._is_whitelisted(cleaned):
                continue
            offset = raw.find(cleaned)
            start = m.start(1) + max(0, offset)
            end = start + len(cleaned)
            _record(cleaned, EntityCategory.COMPANY, DetectionSource.L1_BUSINESS, 0.94, start, end)
            if cleaned not in detected_companies:
                detected_companies.append(cleaned)

        # 4. Explicit alias definitions ("杭州星河科技有限公司（以下简称“星河”）") + heuristic alias discovery
        for m in _EXPLICIT_ALIAS_RE.finditer(text):
            comp_clean = _clean_company_candidate(m.group(1))
            defined_alias = m.group(2).strip()
            if (
                comp_clean in buckets
                and len(defined_alias) >= 2
                and defined_alias != comp_clean
                and defined_alias not in _GENERIC_DEFINED_ALIASES
                and defined_alias not in _GENERIC_ALIAS_STOPWORDS
                and not self._is_whitelisted(defined_alias)
            ):
                buckets[comp_clean]["aliases"].add(defined_alias)

        # Mask out full company spans first so we only attach aliases that genuinely appear independently
        masked_for_alias = text
        for comp in sorted(detected_companies, key=len, reverse=True):
            masked_for_alias = masked_for_alias.replace(comp, " " * len(comp))

        for comp in detected_companies:
            if comp not in buckets:
                continue
            for cand in generate_company_short_candidates(comp):
                if self._is_whitelisted(cand):
                    continue
                if cand in masked_for_alias:
                    matches = list(re.finditer(re.escape(cand), masked_for_alias))
                    if matches:
                        buckets[comp]["aliases"].add(cand)
                        buckets[comp]["occurrences"] += len(matches)
                        if len(buckets[comp]["contexts"]) < 3:
                            first = matches[0]
                            buckets[comp]["contexts"].append(_extract_snippet(text, first.start(), first.end()))
                        # Avoid double-counting shorter sub-alias inside an already found alias
                        masked_for_alias = masked_for_alias.replace(cand, " " * len(cand))

        # 5. Role-triggered Chinese person names
        for m in _PERSON_ROLE_RE.finditer(text):
            name = m.group(1).strip()
            if len(name) >= 2 and not self._is_whitelisted(name):
                _record(name, EntityCategory.PERSON, DetectionSource.L1_BUSINESS, 0.88, m.start(1), m.end(1))

        # Convert buckets to sorted ScanFindings
        findings: List[ScanFinding] = []
        for canon, b in buckets.items():
            findings.append(
                ScanFinding(
                    id=uuid.uuid4().hex[:10],
                    text=canon,
                    canonical_text=canon,
                    category=b["category"],
                    source=b["source"],
                    confidence=round(b["confidence"], 2),
                    selected=b["confidence"] >= 0.80,
                    occurrences=b["occurrences"],
                    sample_contexts=b["contexts"],
                    aliases=sorted(b["aliases"], key=len, reverse=True),
                )
            )

        findings.sort(key=lambda f: (-f.confidence, -f.occurrences, -len(f.text)))
        return findings
