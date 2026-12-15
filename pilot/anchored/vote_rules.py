"""Attribution checks on source anchors. Never upgrade a model's abstention."""
import re
import unicodedata

from contract import SLOTS


def compact(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).upper()


def vote_block(slot, card, primary):
    if not card["vote_eligible"]:
        return None
    basis = card.get("vote_basis")
    if basis is not None:  # Frozen responses before P1 have no basis.
        wanted = {"curve": "curve", "overall_portfolio": "portfolio"}.get(
            slot, "neutral" if card["direction"] == 0 else "single")
        if basis != wanted:
            return "计票依据与槽位或方向不一致"
        anchors = set(card.get("vote_pids", []))
        if not anchors or not anchors.issubset(primary):
            return "缺少有效直接计票证据"
        primary = {pid: primary[pid] for pid in anchors}
    if slot in ("overall_portfolio", "curve"):
        return None
    texts = [compact(p["text"]) for p in primary.values()]
    # A historical indicator plus an unqualified market comment does not
    # renew a futures signal. Do not remove independently supported cash calls.
    future = re.fullmatch(r"(TS|TF|TL|T)(?:\d{4})?(?:\(\d+年期国债期货\))?", compact(card["raw_tenor"]))
    if future:
        symbol = re.escape(future[1])
        clauses = [c for t in texts for c in re.split(r"[。；;！？]", t)
                   if re.search(r"(?<![A-Z])"+symbol+r"(?![A-Z])|国债期货", c)]
        if clauses and all(re.search(r"(?:此前|前期|上期|曾经|上周).{0,16}"+symbol, c)
                           and not re.search(r"本期|目前|仍然|继续|重申|维持|当前|建议|本周", c)
                           for c in clauses):
            return "仅有往期期货信号，缺少本期合约方向"
    if card["direction"] == 0 and card["target_low"] is None:
        bounded = re.search(r"[上下]行空间(?:或|将|可能|仍|较|受到|受|相对)*(?:有?限|约束|不大|收窄)",
                            compact(card["action"] + card["target_note"] + card["logic"]))
        # Compare within a tenor clause. Elsewhere in a long paragraph
        # "持有体验" or "政策观望预期" may describe entirely different actors.
        neutral = r"震荡|振荡|盘整|建议观望|维持观望|持有为主|继续持有|维持中性|区间运行|维持仓位"
        match = {"short_1_3y": r"[123一二三](?:年|Y)|短端",
                 "mid_5_7y": r"[567五六七](?:年|Y)|中端",
                 "cgb_10y": r"10Y|10年|十年",
                 "ultra_30y": r"(?:15|20|30|50)(?:年|Y)|超长"}[slot]
        clauses = [c for text in texts for c in re.split(r"[。;！？]", text)
                   if re.search(r"(?<![0-9二三四五六七八九])(?:" + match + ")", c)]
        if bounded and not any(re.search(neutral, c) for c in clauses):
            return "仅提示空间受限，未独立表态中性"
    return None


def link_outlook(cards, rows):
    """Recover a shared outlook from scoped paragraphs without another vote."""
    by_bucket = {c["bucket"]: c for c in cards}
    overall = by_bucket.get(SLOTS["overall_portfolio"])
    ultra = by_bucket.get(SLOTS["ultra_30y"])
    if not overall or not ultra or ultra["vote_eligible"]:
        return
    if "品种利差" not in ultra["instrument_scope"] + ultra["action"] or overall["vote_eligible"]:
        return
    for p in rows:
        if p["pid"] not in overall["evidence_pids"]:
            continue
        if not re.search(r"超长(?:期)?(?:利率)?债.*(?:展望|策略|建议)", compact(p.get("heading", ""))):
            continue
        text = compact(p["text"])
        label = re.match(r"((?:15|20|30|50)(?:年期?|Y)国债):", text)
        if not label or label[1] in compact(ultra["action"] + ultra["raw_tenor"]):
            continue
        # Require the same affirmative statement in the source and in review.
        claim = re.search(r"(?:当前|目前|后续)?债市(?:仍有|仍存在|存在|具有)交易性?机会", text)
        if not claim or claim[0] not in compact(overall["action"]):
            continue
        if re.search(r"此前|上期|并非|不认为|不能认为|如果|假如|若|是否|未必|不代表|并不", text[:claim.end()]):
            continue
        # Preserve a contiguous excerpt even when the thesis follows a long review.
        match = re.search(r"\s*".join(map(re.escape, claim[0])), p["text"])
        if not match or match.end() - match.start() > 180:
            continue
        ultra["outlook_anchor"] = (p["pid"], match.end())
        ultra["action"] = f'{label[1]}展望提到“{claim[0]}”，属债市整体判断，未据此投单边票。' + ultra["action"]
        ultra["raw_tenor"] += "；" + label[1] + "（展望背景）"
        ultra["instrument_scope"] += "；" + label[1] + "展望中的债市判断"
        if p["pid"] not in ultra["evidence_pids"]:
            ultra["evidence_pids"].append(p["pid"])
            ultra["evidence"].append({k:p[k] for k in ("pid","page","text")})
        break

def public_excerpt(card, evidence):
    """Return one original source slice, keeping the public 180-character cap."""
    pid, end = card.get("outlook_anchor", (None, 0))
    text = evidence["text"]
    start = max(0, end - 180) if evidence["pid"] == pid else 0
    return dict(page=evidence["page"], pid=evidence["pid"], text=text[start:start+180],
                excerpt=len(text) > 180)
