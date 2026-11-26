"""把用量和同一条视频证据中的食材、数量、单位配对。"""

import copy
import re
import unicodedata

from opencc import OpenCC

from .asr import stamp

UNSPECIFIED = "适量（视频未说明）"
_SIMPLIFY = OpenCC("t2s")
_DIGITS = dict(zip("零〇一二两三四五六七八九", "001223456789"))
_SCALES = {"十": 10, "百": 100, "千": 1000}
_MEASURE = r"(?:毫升|千克|大勺|小勺|汤匙|茶匙|小把|小撮|[克斤两个颗只根片瓣勺匙杯碗把块条张粒枚段朵袋包盒罐瓶撮升倍])"
_APPROX = r"(?:大约|大概|约)?"
_QUAL = r"(?:适量|少许|少量|若干|1点点|1点|酌量|按口味)"
_NUMBER = r"\d+(?:[./]\d+)?(?:[-~到至]\d+(?:[./]\d+)?)?"
_AMOUNT = rf"(?:{_NUMBER}{_MEASURE}|{_QUAL})"


def _number(match):
    value = match.group()
    # “两勺”里的“两”是 2，“二两”或“半两”里的末字是重量单位。
    prev = match.string[match.start() - 1] if match.start() else ""
    if value == "两" and (prev.isdigit() or prev == "半"):
        return value
    has_unit = len(value) > 1 and value.endswith("两")
    if has_unit:
        value = value[:-1]
    suffix = "两" if has_unit else ""
    if not any(ch in _SCALES for ch in value):
        return "".join(_DIGITS[ch] for ch in value) + suffix
    total, digit = 0, None
    for ch in value:
        if ch in _SCALES:
            total += (digit if digit is not None else 1) * _SCALES[ch]
            digit = None
        else:
            digit = int(_DIGITS[ch])
    return str(total + (digit or 0)) + suffix


def normalize(text):
    text = _SIMPLIFY.convert(unicodedata.normalize("NFKC", text)).lower()
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[零〇一二两三四五六七八九十百千]+", _number, text)
    text = re.sub(r"(?<=\d)点(?=\d)", ".", text)
    text = text.replace("1半", "0.5").replace("半", "0.5")
    text = re.sub(r"(?<![\d/])1/2(?![\d/])", "0.5", text)
    text = re.sub(
        r"(?<=\d)(kg|ml|g|l)(?![a-z])",
        lambda m: {"kg": "千克", "ml": "毫升", "g": "克", "l": "升"}[m[1]],
        text,
    )
    return text.replace("公斤", "千克")


def amount_matches(name, amount, text, names):
    name, amount = normalize(name), normalize(amount)
    if not name or not re.fullmatch(_APPROX + _AMOUNT, amount):
        return False
    variants = sorted({normalize(n) for n in names if n}, key=len, reverse=True)
    ingredients = re.compile("|".join(map(re.escape, variants)))
    target = re.escape(amount)
    left_amount = re.compile(rf"(?<![\d./]){_APPROX}{target}(?:的)?$")
    right_amount = re.compile(rf"^(?:用量为|用量|需要|用|放|加|取|为)?{_APPROX}{target}(?![\d./~至到-])")
    for clause in re.split(r"[,，、。！？!?;；\n]|(?<!\d)\.|\.(?!\d)", normalize(text)):
        found = list(ingredients.finditer(clause))
        if not found:
            continue
        # 连写枚举如“糖5克盐2克”或“五克糖两克盐”，从第一项判定用量的位置。
        amount_first = re.search(_AMOUNT + r"(?:的)?$", clause[: found[0].start()])
        for i, item in enumerate(found):
            if item.group() != name:
                continue
            left = clause[found[i - 1].end() if i else 0 : item.start()]
            right = clause[item.end() : found[i + 1].start() if i + 1 < len(found) else len(clause)]
            if (len(found) == 1 or amount_first) and left_amount.search(left):
                return True
            if (len(found) == 1 or not amount_first) and right_amount.search(right):
                return True
    return False


def check_amounts(ingredients, lines):
    by_id = {s["id"]: s for s in lines}
    names = [ing["name"] for ing in ingredients]
    checks = []
    for ing in ingredients:
        line = by_id.get(ing["evidence_id"])
        amount = ing["amount"].strip()
        if not amount or amount == UNSPECIFIED:
            status, shown = "未说明", UNSPECIFIED
        elif (
            line
            and line.get("origin") != "参考资料画面"
            and ing["amount_source"] == line["source"]
            and amount_matches(ing["name"], amount, line["text"], names)
        ):
            status, shown = "已核对", amount
        else:
            status, shown = "待核", amount + "（待核）"
        checks.append({"name": ing["name"], "amount": shown, "status": status, "line": line})
    return checks


_LABEL_NUMBER = r"(?:\d+(?:[./]\d+)?(?:[-~～到至]\d+(?:\.\d+)?)?|[半一二两三四五六七八九十百千]+)"
_LABEL_VALUE = (
    _LABEL_NUMBER
    + r"\s*(?:kg|ml|g|毫升|千克|公斤|小勺|大勺|汤匙|茶匙|克|斤|个|颗|枚|只|根|段|片|瓣|勺|匙|杯|碗|把|粒|袋|盒|罐)"
)
_LABEL = re.compile(
    r"([\u3400-\u9fff]{1,12}(?:[/／][\u3400-\u9fff]{1,8})?)\s*((?:大约|约)?"
    + _LABEL_VALUE
    + r"(?:\s*(?:大约|约)"
    + _LABEL_VALUE
    + r")?(?:\s*\([^()]{1,30}\))?)",
    re.IGNORECASE,
)
_PROSE = re.compile(
    r"加入|放入|倒入|切成|准备|需要|取出|分钟|翻炒|炒至|搅拌|打入|调入|大火|小火|再用|大概|锅中|"
    r"还有|这个|那个|满满|我们|我来|厨房|走进|要求|规定|推荐|售价|只要|至少|不要|应该|最后|然后|可以|记得|请|使用|喜欢|搁点|切好|增加|减少"
)
_PRIORITY = {"简介": 0, "字幕": 1, "画面文字": 2, "旁白": 3}
_REFERENCE = re.compile(r"国家标准|地方标准|新标准|旧版标准|行业标准|个回答|本报讯|营养素参考值|征求意见稿")
_BILINGUAL_LABEL = re.compile(
    r"(?P<name>[\u3400-\u9fff]{1,14})\s*[a-z][a-z -]*?\s*"
    r"(?:\(\s*(?P<approx>约)\s*(?:about)?\s*\))?\s*"
    r"(?P<amount>" + _LABEL_VALUE + r"|适量|少许)\s*(?:/\s*[a-z]+|by\s*taste)?",
    re.IGNORECASE,
)


def mark_reference_images(lines):
    """报道、搜索结果和营养标签保留给总结作背景，不作为作者实际下锅的用量表。"""
    periods = [(r["start"], r["end"]) for r in lines if r.get("file") and _REFERENCE.search(r["text"])]
    return [
        {**r, "origin": "参考资料画面"}
        if r.get("file") and any(start < r["end"] and r["start"] < end for start, end in periods)
        else r
        for r in lines
    ]


def ingredient_key(name):
    name = _SIMPLIFY.convert(name.strip())
    name = re.sub(r"^(?:去皮的?|去骨的?|切好的?)", "", name)
    # 剂型有时是字卡和口述的唯一区别。保留“生抽/老抽”“葱/小葱”等不同原料。
    aliases = {
        "砂糖": "白糖",
        "糖": "白糖",
        "食盐": "盐",
        "大白菜": "白菜",
        "干粉条": "粉条",
        "姜片": "姜",
        "生姜": "姜",
        "蒜片": "蒜",
        "大蒜": "蒜",
        "葱花": "葱",
        "大葱": "葱",
        "西红柿": "番茄",
        "肥油丁": "肥油",
        "清水或开水": "水",
        "清水": "水",
        "食用油": "油",
        "鲜鸡蛋": "鸡蛋",
        "葱花或香菜": "香菜/葱花",
        "香菜或葱花": "香菜/葱花",
        "葱花/香菜": "香菜/葱花",
    }
    return aliases.get(name, name)


def measured_labels(lines):
    observations = []
    for row in lines:
        if row["source"] not in ("画面文字", "字幕", "简介") or row.get("origin") == "参考资料画面":
            continue
        value = unicodedata.normalize("NFKC", row["text"])
        # 逗号分隔的配料可带括号，例如“3颗(三个蛋黄,一个蛋白)”。逐格验证，保留同一行其余清晰的食材。
        for text in re.split(r"[\n。；;：:]|[,、](?![^()]*\))", value):
            bilingual = _BILINGUAL_LABEL.fullmatch(text.strip())
            if bilingual:
                observations.append(
                    (bilingual["name"], (bilingual["approx"] or "") + bilingual["amount"], row)
                )
                continue
            matches = list(_LABEL.finditer(text))
            if not matches:
                continue
            rest = _LABEL.sub("", text)
            # 只自动采纳“名称＋用量”的字卡或原料清单。做法句由模型联系上下文。
            if re.search(r"[\u3400-\u9fff\da-zA-Z]", rest.strip(" ，、,。；;()（）")):
                continue
            for m in matches:
                name, amount = (
                    m[1],
                    m[2].replace(" ", "").replace("(", "（").replace(")", "）").replace(",", "，"),
                )
                if (
                    _PROSE.search(name)
                    or "里装" in name
                    or name.startswith(("我", "你", "他", "它", "这", "那", "来", "将", "再", "大约"))
                    or name in ("加", "用", "取", "放", "倒", "约", "为", "第", "有", "再", "共")
                ):
                    continue
                observations.append((name, amount, row))
    # 针对相同用量已有清晰读数的字形误识。没有原片佐证时保留读数供核对。
    observed = {(name, amount) for name, amount, _ in observations}
    return [
        (name, amount, row)
        for name, amount, row in observations
        if not (name.startswith("一") and (name[1:], amount) in observed)
        and not ("自" in name + amount and (name.replace("自", "白"), amount.replace("自", "白")) in observed)
    ]


def apply_evidence(data, lines):
    """保留明确字卡的用量及出处，把相互矛盾的读数一并交给用户核对。"""
    data = copy.deepcopy(data)
    observations = measured_labels(lines)
    by_key = {}
    for name, amount, row in observations:
        by_key.setdefault(ingredient_key(name), []).append((name, amount, row))
    ingredients = data["ingredients"]
    known = {ingredient_key(i["name"]) for i in ingredients}
    for key, entries in by_key.items():
        if key not in known:
            name, _, _ = entries[0]
            ingredients.append(
                {"name": name, "group": "", "amount": "", "amount_source": "未说明", "evidence_id": ""}
            )
    checks = check_amounts(ingredients, lines)
    by_id = {line["id"]: line for line in lines}
    for item, check in zip(ingredients, checks, strict=True):
        key = ingredient_key(item["name"])
        entries = by_key.get(key, [])
        if not entries:
            continue
        choices = list(entries)
        # 同一种调料可分别用于泥和酱、腌料和汤汁等。按分组的已引用时间分配字卡。
        siblings = [s for s in ingredients if ingredient_key(s["name"]) == key]
        if len(siblings) > 1 and len({s["group"] for s in siblings}) > 1:
            anchors = [(s, by_id[s["evidence_id"]]["start"]) for s in siblings if s["evidence_id"] in by_id]
            if len(anchors) == len(siblings) and len({t for _, t in anchors}) == len(anchors):
                choices = [
                    c for c in choices if min(anchors, key=lambda a: abs(a[1] - c[2]["start"]))[0] is item
                ]
                if not choices:
                    continue
        if check["status"] == "已核对" and re.search(r"\d", normalize(check["amount"])):
            choices.append((item["name"], check["amount"], check["line"]))

        def main_amount(value):
            return normalize(re.split(r"[（(]|(?<=\w)约", value, maxsplit=1)[0])

        choices.sort(key=lambda o: (_PRIORITY[o[2]["source"]], o[2]["start"]))
        _, value, best = choices[0]
        # 同一数量若还注明了熟重、蛋黄或葱白占比，采用有补充说明的完整字卡。
        _, value, best = max(
            (c for c in choices if main_amount(c[1]) == main_amount(value)), key=lambda c: len(c[1])
        )
        item.update(amount=value, amount_source=best["source"], evidence_id=best["id"])
        check.update(amount=value, status="已核对", line=best)
        alternative = {}
        for _, other, row in choices:
            base, other_base = main_amount(value), main_amount(other)
            left = re.findall(_NUMBER, normalize(value)[len(base) :])
            right = re.findall(_NUMBER, normalize(other)[len(other_base) :])
            if other_base != base or (left and right and left != right):
                alternative.setdefault(normalize(other), (other, row))
        if alternative:
            check["status"] = "多处用量待核"
            check["amount"] = value + "（待核）"
            check["alternatives"] = [{"amount": v, "line": r} for v, r in alternative.values()]
            more = "、".join(f"{v}（{stamp(r['start'])}）" for v, r in alternative.values())
            data["unknowns"].append(
                f"{item['name']}在{stamp(best['start'])}标为{value}，另见{more}，请回看原片。"
            )
    return data, checks
