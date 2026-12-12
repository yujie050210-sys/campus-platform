"""Deterministic ASCII tokens, overlapping CJK bigrams and campus synonyms."""
import re

SYNONYM_GROUPS = (
    ("挂科", "不及格", "未通过", "重修", "重读", "补考"),
    ("查重", "文字复制比", "复制比", "重复率", "学术不端检测"),
    ("保研", "推荐免试", "推免"),
    ("绩点", "gpa", "平均学分绩点"),
    ("奖学金", "国家奖学金", "励志奖学金", "评奖"),
    ("助学金", "困难认定", "资助", "助学贷款"),
    ("转专业", "专业调整", "调换专业"),
    ("休学", "复学", "保留学籍"),
    ("退学", "学籍警示", "学业预警"),
    ("缓考", "缺考", "免考"),
    ("毕业设计", "毕业论文", "开题", "答辩"),
    ("选课", "退选", "补选", "学分上限"),
    ("第二课堂", "素质拓展", "创新学分"),
)
_TOKENS = re.compile(r"[a-z0-9]+|[\u3400-\u4dbf\u4e00-\u9fff]+", re.I)


def tokenize_for_fts(text: str) -> str:
    result = []
    for part in _TOKENS.findall(text.lower()):
        if part.isascii() or len(part) == 1:
            result.append(part)
        else:
            result.extend(part[i:i + 2] for i in range(len(part) - 1))
    return " ".join(result)


def expand_synonyms(text: str) -> str:
    lower = text.lower()
    return " ".join([lower] + [term for group in SYNONYM_GROUPS
                                if any(t in lower for t in group) for term in group])


def equivalent_text(text: str) -> str:
    """Canonical group tokens count once; unrelated words retain their meaning."""
    result = text.lower()
    for index, group in enumerate(SYNONYM_GROUPS):
        result = re.sub("|".join(re.escape(t) for t in sorted(group, key=len, reverse=True)),
                        f" synonym{index} ", result)
    return result
