import copy
import unittest

from jsonschema import validate, ValidationError
from reader import finish, read_index, open_cache
from test_reader import IDX, P, Q, R, card, slots
from contract import STAGE2
from vote_rules import public_excerpt


def apply(text, **values):
    idx = copy.deepcopy(IDX)
    idx["paragraphs"][0]["text"] = text
    idx["paragraphs"][1]["text"] = "另一段"
    review = slots(**values)
    validate(review, STAGE2)
    return finish({}, idx, [], review)["cards"]


class Attribution(unittest.TestCase):
    def test_shared_market_view_not_new_vote(self):
        idx = copy.deepcopy(IDX)
        idx["paragraphs"][1].update(heading="市场 / 超长债投资展望",
                                    text="30 年国债：" + "回顾。" * 100 + "我们认为当前债市存在交易性\n机会。")
        ultra = card(raw_tenor="20年国开债", instrument_scope="品种利差",
                     action="品种利差窄幅波动", vote_basis="display", vote_eligible=False, vote_pids=[])
        portfolio = card(action="当前债市存在交易性机会", vote_eligible=False,
                         vote_basis="display", vote_pids=[], evidence_pids=[Q])
        curve = card(vote_basis="curve", direction=1, action="利差趋平")
        review = slots(ultra_30y=ultra, overall_portfolio=portfolio, curve=curve)
        original = copy.deepcopy(review)
        def run():
            return finish({}, idx, [], review)["cards"]
        cards = run()
        self.assertEqual(review, original)
        self.assertEqual([c["vote_eligible"] for c in cards], [False, True, False])
        self.assertIn("30年国债", cards[0]["action"])
        self.assertIn("品种利差", cards[0]["action"])
        self.assertEqual(cards[0]["evidence"][-1]["pid"], Q)
        quote = public_excerpt(cards[0],cards[0]["evidence"][-1])
        self.assertIn("交易性\n机会",quote["text"])
        self.assertIn(quote["text"],idx["paragraphs"][1]["text"])
        self.assertEqual(len(quote["text"]),180)
        self.assertEqual(run(), cards)
        idx["paragraphs"][1]["heading"] = "历史回顾"
        self.assertEqual(run()[0]["action"], ultra["action"])
        idx["paragraphs"][1].update(heading="超长债策略",text="30年国债：不认为当前债市存在交易性机会。")
        self.assertEqual(run()[0]["action"], ultra["action"])

    def test_bound_neutral_and_real_range(self):
        text = "机构处于中性，权益持有体验不佳。10年国债下行空间或受约束。"
        c = card(action="10年收益率下行空间有限", logic="未给方向")
        self.assertFalse(apply(text,cgb_10y=c)[0]["vote_eligible"])
        self.assertTrue(apply(text+"10年国债仍建议观望。",cgb_10y=c)[0]["vote_eligible"])
        c.update(target_low=1.5, target_high=1.6, target_unit="%")
        self.assertTrue(apply(text+"预计10年1.5-1.6%。",cgb_10y=c)[0]["vote_eligible"])

    def test_past_and_current_futures(self):
        c = card(raw_tenor="TL", direction=1, vote_basis="single")
        prior = "此前将TL20日均线作为信号，调整是配置机会。"
        self.assertFalse(apply(prior,ultra_30y=c)[0]["vote_eligible"])
        self.assertTrue(apply(prior+"本周仍看多TL。",ultra_30y=c)[0]["vote_eligible"])
        c["raw_tenor"] = "30年国债；TL"
        self.assertTrue(apply(prior+"30年国债建议逢低买入。",ultra_30y=c)[0]["vote_eligible"])

    def test_mismatched_basis_or_unanchored_vote(self):
        for change in [dict(vote_basis="display"),dict(vote_basis="curve"),
                       dict(vote_basis="single"),dict(vote_pids=[]),dict(vote_pids=[R]),
                       dict(vote_pids=["fake"]),dict(vote_pids=[Q],drivers=[
                           dict(layer="基本面",impact="中性",phrase="背景",pids=[Q])])]:
            with self.subTest(change=change):
                self.assertFalse(apply("十年建议观望。",cgb_10y=card(**change))[0]["vote_eligible"])
        self.assertFalse(apply("分析师：张三",cgb_10y=card())[0]["vote_eligible"])
        self.assertFalse(apply("十年观望",cgb_10y=card(vote_eligible=False))[0]["vote_eligible"])

    def test_mixed_metadata_and_foreign_anchor(self):
        good = card(vote_pids=[P,Q],evidence_pids=[P,Q])
        rows = [dict(row,text=text) for row,text in zip(IDX["paragraphs"],
                ["分析师：张三","十年国债建议维持观望。"])]
        def result():
            return finish({},dict(IDX,paragraphs=rows),[],slots(cgb_10y=good))["cards"][0]
        self.assertTrue(result()["vote_eligible"])
        self.assertEqual(result()["vote_pids"],[Q])
        good["vote_pids"].append("fake")
        self.assertFalse(result()["vote_eligible"])

    def test_strict_schema_and_replay(self):
        c = card(vote_basis="single",direction=1,action="看多十年")
        for key in ("vote_basis","vote_pids"):
            broken=c.copy()
            del broken[key]
            with self.assertRaises(ValidationError):
                validate(slots(cgb_10y=broken),STAGE2)
        calls=[]
        def fake(model,stage,prompt,payload,schema):
            calls.append(stage)
            return ({"candidates":[]} if stage=="stage1" else slots(cgb_10y=c)), {}
        index=copy.deepcopy(IDX)
        index["paragraphs"][0]["text"]="本周看多十年国债。"
        db=open_cache(":memory:")
        self.addCleanup(db.close)
        result=read_index(index,{},db,invoke=fake)
        self.assertTrue(result["output"]["cards"][0]["vote_eligible"])
        self.assertEqual(read_index(index,{},db,offline=True),result)
        self.assertEqual(calls,["stage1","stage2"])
