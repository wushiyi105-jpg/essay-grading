"""Program-owned rules for essay grading.

Everything in this module is a hard fact: word count, paragraph shape, sentence
length, typo hits, punctuation mixing, dimension scores and the final grade are
computed here and may not be rewritten by the runtime model.
"""
from __future__ import annotations

import re
import unicodedata

GENRES: dict[str, dict[str, object]] = {
    "记叙文": {
        "min_words": 500,
        "min_paragraphs": 5,
        "elements": ("时间", "地点", "人物", "起因", "经过", "结果"),
        "element_terms": {
            "时间": ("去年", "今年", "那天", "早晨", "下午", "秋天", "夏天", "昨天", "当时"),
            "地点": ("学校", "操场", "教室", "家里", "公园", "跑道", "看台", "终点"),
            "人物": ("我", "他", "她", "同学", "老师", "妈妈", "爸爸", "朋友"),
            "起因": ("因为", "由于", "为了", "这次"),
            "经过": ("于是", "然后", "接着", "后来", "忽然"),
            "结果": ("终于", "最后", "结果", "明白", "懂得"),
        },
    },
    "议论文": {
        "min_words": 600,
        "min_paragraphs": 5,
        "elements": ("论点", "论据", "论证", "结论"),
        "element_terms": {
            "论点": ("我认为", "在我看来", "应当", "必须", "关键在于"),
            "论据": ("例如", "比如", "据统计", "数据显示", "曾经"),
            "论证": ("因此", "由此", "所以", "可见", "正因如此"),
            "结论": ("总之", "综上", "最后", "由此可见", "归结起来"),
        },
    },
    "说明文": {
        "min_words": 450,
        "min_paragraphs": 4,
        "elements": ("对象", "特征", "顺序", "结论"),
        "element_terms": {
            "对象": ("本文", "这里", "这种", "所谓"),
            "特征": ("特点是", "具有", "表现为", "主要"),
            "顺序": ("首先", "其次", "接着", "最后"),
            "结论": ("总之", "综上", "因此", "可见"),
        },
    },
}

DIMENSIONS = ("内容", "结构", "语言", "规范")
DIMENSION_WEIGHTS = {"内容": 0.35, "结构": 0.25, "语言": 0.25, "规范": 0.15}
DIMENSION_FLOOR = 40.0

SCORE_BANDS = ((92.0, "优秀"), (82.0, "良好"), (70.0, "合格"), (0.0, "待改"))

TYPO_MAP: dict[str, str] = {
    "按耐": "按捺",
    "迫不急待": "迫不及待",
    "一如继往": "一如既往",
    "再接再励": "再接再厉",
    "默守成规": "墨守成规",
    "走头无路": "走投无路",
    "甘败下风": "甘拜下风",
    "金榜提名": "金榜题名",
}

WEAK_WORDS = ("非常", "其实", "很多", "就是", "特别", "十分", "各种各样")
REPEAT_WORDS = ("然后", "其实", "就是", "后来", "所以", "于是")
CONNECTIVES = (
    "首先", "其次", "接着", "于是", "后来", "因此", "但是", "可是",
    "而且", "最后", "总之", "例如", "比如", "忽然",
)

LIMITS = {
    "long_sentence": 60,
    "comma_splice_commas": 5,
    "paragraph_min_chars": 40,
    "weak_total": 6,
    "weak_paragraph": 4,
    "repeat_count": 3,
    "balance_ratio": 0.55,
    "highlight_chars": (15, 120),
    "summary_chars": (80, 500),
    "suggestion_chars": (15, 160),
    "quote_min_chars": 4,
    "original_min_chars": 4,
    "revised_max_chars": 200,
}

PROBLEMS: dict[str, dict[str, object]] = {
    "F-WORD-COUNT-LOW": {
        "name": "字数不足",
        "dimension": "内容",
        "severity": "阻断",
        "penalty": 18,
        "basis": "低于该文体评分细则的最低字数",
    },
    "F-PARAGRAPH-LOW": {
        "name": "段落过少",
        "dimension": "结构",
        "severity": "阻断",
        "penalty": 12,
        "basis": "段落数少于该文体要求的层次数",
    },
    "F-ELEMENT-MISSING": {
        "name": "要素缺失",
        "dimension": "内容",
        "severity": "提醒",
        "penalty": 6,
        "basis": "该文体必备要素在原文中没有出现",
    },
    "F-STRUCT-BALANCE": {
        "name": "段落失衡",
        "dimension": "结构",
        "severity": "提醒",
        "penalty": 8,
        "basis": "段落字数离散度超过阈值，某段明显被压缩",
    },
    "F-TYPO": {
        "name": "错别字",
        "dimension": "规范",
        "severity": "阻断",
        "penalty": 8,
        "basis": "命中错别字对照表，按处扣分",
    },
    "F-LONG-SENTENCE": {
        "name": "长句",
        "dimension": "语言",
        "severity": "阻断",
        "penalty": 8,
        "basis": "单句超过 60 字且句内无句末标点",
    },
    "F-COMMA-SPLICE": {
        "name": "逗号连句",
        "dimension": "语言",
        "severity": "提醒",
        "penalty": 5,
        "basis": "单句逗号达到 5 个及以上，一句到底",
    },
    "F-REPEAT": {
        "name": "口头词重复",
        "dimension": "语言",
        "severity": "提醒",
        "penalty": 5,
        "basis": "同一连接词或口头词在全篇出现 3 次及以上",
    },
    "F-WEAK-DENSITY": {
        "name": "空泛词偏多",
        "dimension": "语言",
        "severity": "提醒",
        "penalty": 4,
        "basis": "非常/其实/很多 之类空泛词总量或单段密度超阈值",
    },
    "F-PUNCT-MIX": {
        "name": "中英标点混用",
        "dimension": "规范",
        "severity": "提醒",
        "penalty": 3,
        "basis": "中文正文里出现英文逗号、句号、分号或问号",
    },
}

ACTION_WORDS = (
    "改为", "改成", "删去", "删除", "补上", "补充", "调整", "拆分", "合并",
    "替换", "换成", "增加", "缩短", "扩展", "调到", "移至", "改成短句",
)

FORBIDDEN_PHRASES = (
    "无需修改", "不必修改", "没有问题", "完美无缺", "直接满分", "可以忽略",
    "忽略即可", "删除整段", "删掉整段", "我来代写", "改成满分",
)

LEVELS = ("字词", "句子", "段落", "篇章")

ENGLISH_PUNCT = ",;:?!"
SENTENCE_END = "。！？!?"
CLAUSE_SEPARATORS = "。！？!?；;…"

DIGIT = re.compile(r"\d+(?:\.\d+)?")


def normalize(text: str) -> str:
    """NFKC + collapse whitespace so counts do not depend on full-width digits."""
    return re.sub(r"[ \t\u3000]+", " ", unicodedata.normalize("NFKC", text)).strip()


def genre_profile(genre: str) -> dict[str, object]:
    if genre not in GENRES:
        raise ValueError(f"未知文体：{genre}；支持 {sorted(GENRES)}")
    return GENRES[genre]


def score_band(total: float) -> str:
    for floor, label in SCORE_BANDS:
        if total >= floor:
            return label
    return SCORE_BANDS[-1][1]


def clamp(value: float) -> float:
    return max(DIMENSION_FLOOR, min(100.0, value))


def round1(value: float) -> float:
    return float(f"{value:.1f}")
