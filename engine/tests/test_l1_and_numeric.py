from maskdesk.detectors.l1_rules import (
    L1RuleDetector,
    is_valid_cn_id_card,
    is_valid_credit_code,
    is_valid_luhn,
)
from maskdesk.models import CustomTerm, EntityCategory
from maskdesk.transforms.numeric import (
    scale_text_amounts,
    shift_text_dates,
    unscale_text_amounts,
    unshift_text_dates,
)


def _make_valid_id_card(body17: str) -> str:
    weights = [7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2]
    check_map = "10X98765432"
    chk = check_map[sum(int(body17[i]) * weights[i] for i in range(17)) % 11]
    return body17 + chk


def _make_valid_credit_code(body17: str) -> str:
    charset = "0123456789ABCDEFGHJKLMNPQRTUWXY"
    weights = [1, 3, 9, 27, 19, 26, 16, 17, 20, 29, 25, 13, 8, 24, 10, 30, 28]
    total = sum(charset.index(body17[i]) * weights[i] for i in range(17))
    rem = 31 - (total % 31)
    if rem == 31:
        rem = 0
    return body17 + charset[rem]


def _make_valid_luhn(prefix: str) -> str:
    total = 0
    for idx, ch in enumerate((prefix + "0")[::-1]):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    chk = (10 - (total % 10)) % 10
    return prefix + str(chk)


def test_checksum_validators():
    valid_id = _make_valid_id_card("33010619900515123")
    assert is_valid_cn_id_card(valid_id)
    assert not is_valid_cn_id_card("330106199005151230" if valid_id[-1] != "0" else "330106199005151231")

    valid_uscc = _make_valid_credit_code("91330100MA27W1234")
    assert is_valid_credit_code(valid_uscc)
    assert not is_valid_credit_code("91330100MA27W12340" if valid_uscc[-1] != "0" else "91330100MA27W12341")

    valid_card = _make_valid_luhn("622202100111234567")
    assert is_valid_luhn(valid_card)
    bad_last = "0" if valid_card[-1] != "0" else "1"
    assert not is_valid_luhn(valid_card[:-1] + bad_last)


def test_l1_business_entities_whitelist_and_alias_clustering():
    valid_id = _make_valid_id_card("33010619900515123")
    valid_uscc = _make_valid_credit_code("91330100MA27W1234")
    sample = (
        "根据中国证监会和上海证券交易所的监管要求，甲方与杭州星河科技有限公司（统一社会信用代码："
        f"{valid_uscc}）签署协议（合同编号：HT-2025-088）。\n"
        "星河科技法定代表人：陈明远，身份证号"
        f"{valid_id}，联系电话13812345678，邮箱chenmy@xinghe.com。\n"
        "后续星河科技将推进天枢项目交付。"
    )

    detector = L1RuleDetector(
        custom_terms=[CustomTerm(text="天枢项目", category=EntityCategory.CUSTOM)]
    )
    findings = detector.scan(sample)
    by_text = {f.canonical_text: f for f in findings}

    # Public regulators are whitelisted
    assert "中国证监会" not in by_text
    assert "上海证券交易所" not in by_text

    # Full company name cleanly trimmed (no leading "甲方与") AND short alias clustered
    assert "杭州星河科技有限公司" in by_text
    comp = by_text["杭州星河科技有限公司"]
    assert comp.category == EntityCategory.COMPANY
    assert "星河科技" in comp.aliases
    assert comp.occurrences >= 3

    # PII & role-triggered person & custom term all detected
    assert by_text["陈明远"].category == EntityCategory.PERSON
    assert by_text[valid_id].category == EntityCategory.ID_CARD
    assert by_text[valid_uscc].category == EntityCategory.CREDIT_CODE
    assert by_text["13812345678"].category == EntityCategory.PHONE
    assert by_text["chenmy@xinghe.com"].category == EntityCategory.EMAIL
    assert by_text["HT-2025-088"].category == EntityCategory.CONTRACT_NO
    assert by_text["天枢项目"].category == EntityCategory.CUSTOM

    # Verify internal verb boundary trimming ("林知行代表杭州星河科技有限公司" -> "杭州星河科技有限公司")
    trimmed = detector.scan("林知行代表杭州星河科技有限公司在杭州市西湖区签约。")
    assert "杭州星河科技有限公司" in {f.canonical_text for f in trimmed}
    assert "林知行代表杭州星河科技有限公司" not in {f.canonical_text for f in trimmed}


def test_precision_numeric_scaling_and_date_shifting():
    text = (
        "2025年3月15日签订合同第3条约定：2025年度采购金额为1,000.00万元，"
        "增值税税率13%，预付款¥200,000.00，交付截止日期为2025-06-30。"
    )
    factor = 0.73
    shift = 30

    scaled = scale_text_amounts(text, factor)
    assert "2025年度" in scaled
    assert "第3条" in scaled
    assert "13%" in scaled
    assert "730.00万元" in scaled
    assert "¥146,000.00" in scaled

    shifted = shift_text_dates(scaled, shift)
    assert "2025年4月14日" in shifted
    assert "2025-07-30" in shifted
    assert "2025年度" in shifted

    # Reverse back to exact numerical values & dates
    unshifted = unshift_text_dates(shifted, shift)
    restored = unscale_text_amounts(unshifted, factor)
    assert "2025年3月15日" in restored
    assert "2025-06-30" in restored
    assert "1000.00万元" in restored
    assert "¥200,000.00" in restored
    assert "2025年度" in restored
    assert "第3条" in restored
    assert "13%" in restored
