# -*- coding: utf-8 -*-
"""拼音音节、双拼切分、真词查询。"""
from __future__ import annotations

import json
from functools import lru_cache

from .config import ASSETS

SYL = frozenset("""
a ai an ang ao ba bai ban bang bao bei ben beng bi bian biao bie bin bing bo bu
ca cai can cang cao ce cen ceng cha chai chan chang chao che chen cheng chi chong chou
chu chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo
da dai dan dang dao de dei den deng di dia dian diao die ding diu dong dou du duan dui dun duo
e ei en eng er
fa fan fang fei fen feng fo fou fu
ga gai gan gang gao ge gei gen geng gong gou gu gua guai guan guang gui gun guo
ha hai han hang hao he hei hen heng hong hou hu hua huai huan huang hui hun huo
ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue jun
ka kai kan kang kao ke kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo
la lai lan lang lao le lei leng li lia lian liang liao lie lin ling liu long lou lu luan lue lun luo lv lve
ma mai man mang mao me mei men meng mi mian miao mie min ming miu mo mou mu
na nai nan nang nao ne nei nen neng ni nian niang niao nie nin ning niu nong nou nu nuan nue nuo nv nve
o ou
pa pai pan pang pao pei pen peng pi pian piao pie pin ping po pou pu
qi qia qian qiang qiao qie qin qing qiong qiu qu quan que qun
ran rang rao re ren reng ri rong rou ru rua ruan rui run ruo
sa sai san sang sao se sen seng sha shai shan shang shao she shei shen sheng shi shou
shu shua shuai shuan shuang shui shun shuo si song sou su suan sui sun suo
ta tai tan tang tao te teng ti tian tiao tie ting tong tou tu tuan tui tun tuo
wa wai wan wang wei wen weng wo wu
xi xia xian xiang xiao xie xin xing xiong xiu xu xuan xue xun
ya yan yang yao ye yi yin ying yo yong you yu yuan yue yun
za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi
zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo
""".split())


@lru_cache(maxsize=65536)
def _split(s: str) -> tuple:
    return tuple((s[:i], s[i:]) for i in range(1, len(s))
                 if s[:i] in SYL and s[i:] in SYL)


def split2(name: str):
    """返回所有合法双拼切法；缓存不可变内部值，调用者可安全修改返回列表。"""
    s = name.lower()
    if not 2 <= len(s) <= 12 or not s.isascii() or not s.isalpha():
        return []
    return list(_split(s))


@lru_cache(maxsize=1)
def _words() -> dict:
    with open(ASSETS / "words.json", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not data:
        raise ValueError("words.json must be a nonempty object")
    for name, words in data.items():
        if (not split2(name) or name != name.lower() or not isinstance(words, list)
                or not words or any(not isinstance(word, str) for word in words)):
            raise ValueError("invalid words.json entry: %s" % name)
    return data


def is_word(name: str) -> bool:
    return name.lower() in _words()


def word_text(name: str) -> str:
    ws = _words().get(name.lower()) or []
    return "/".join(ws[:2])


def py_text(name: str) -> str:
    sp = split2(name)
    return "+".join(sp[0]) if sp else ""


@lru_cache(maxsize=1)
def _subset() -> tuple:
    with open(ASSETS / "subset57.json", encoding="utf-8") as f:
        data = json.load(f)
    if (not isinstance(data, list) or not data or any(not isinstance(name, str)
            or name != name.lower() or not split2(name) for name in data)
            or len(data) != len(set(data))):
        raise ValueError("subset57.json must contain unique valid two-syllable names")
    return tuple(data)


def subset57() -> list:
    return list(_subset())


def asset_summary() -> dict[str, int]:
    """启动预检：提前加载/校验本地词库，返回可安全记录的规模信息。"""
    words, subset = _words(), _subset()
    selected = set(subset)
    return {"syllables": len(SYL), "words": len(words), "subset_names": len(subset),
            "words_not_in_subset": sum(name not in selected for name in words)}
