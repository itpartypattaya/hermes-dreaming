"""Korean negation in the polarity check (itpartypattaya/hermes-plugin-holographic#233): a fact and its opposite are a
conflict, a negated message is no mention of the fact, and what only looks like a negation is none."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402


def _message(content, day="2026-10-01"):
    return {"content": content, "tokens": dream.sig_tokens(content), "ts": 1.0, "day": day, "sid": "s1", "source": "telegram"}


class KoreanConflictTests(unittest.TestCase):
    def test_the_opposite_is_a_flip(self):
        for fact, entry in (
                ("사용자는 커피를 마신다", "- 사용자는 커피를 마시지 않는다"),  # the minimal pair of the issue
                ("사용자는 커피를 마셔요", "- 사용자는 커피를 안 마신다"),
                ("사용자는 커피를 안 마셔요", "- 사용자는 커피를 매일 마신다"),
                ("사용자는 커피를 못 마신다", "- 사용자는 커피를 마십니다"),
                ("사용자는 닭고기를 다른 고기와 섞지 않기를 선호한다", "- 사용자는 닭고기를 다른 고기와 섞어서 받기를 원한다"),
                ("사용자는 매운 음식을 좋아하지 않아요", "- 사용자는 매운 음식을 좋아한다"),
                ("사용자는 매운 음식을 안 좋아함", "- 사용자는 매운 음식을 좋아함"),
                ("사용자는 자동차가 없다", "- 사용자는 자동차가 있다"),
                ("사용자는 커피를 안 마시는 편이다", "- 사용자는 커피를 마신다"),  # said of the user, not of the next word
                ("사용자는 커피를 마시지 않는 사람이다", "- 사용자는 커피를 마신다"),
                ("사용자는 커피를 마시지 않은 지 오래됐다", "- 사용자는 커피를 마신다"),
                ("사용자는 개발자가 아니다", "- 사용자는 개발자다"),
                ("사용자는 개발자가 아닙니다", "- 사용자는 개발자입니다"),
                ("보고서에 이모지를 쓰지 마세요", "- 보고서에 이모지를 쓴다"),
                ("사용자는 커피를 안 마셨다", "- 사용자는 커피를 마셨다"),
                ("사용자는 커피를 마시지 못합니다", "- 사용자는 커피를 마십니다"),
                ("방에서는 창밖에 차가 안 보여요", "- 방에서는 창밖에 차가 보여요"),  # outside the window, not "only"
                ("사용자는 운전할 수 없어요", "- 사용자는 운전할 수 있어요"),
                ("한국 겨울은 춥지 않다", "- 한국 겨울은 추워요"),  # stems that change their consonant
                ("사용자는 음악을 안 듣는다", "- 사용자는 음악을 들어요"),
                ("사용자는 답을 모르지 않는다", "- 사용자는 답을 몰라요"),
                ("사용자는 내일 학교에 안 갈 거예요", "- 사용자는 내일 학교에 갈 거예요"),
                ("사용자는 커피를 못 마셔요", "- 사용자는 커피를 마실 수 있어요"),
                ("사용자는 커피를 마실 수 없다", "- 사용자는 커피를 마신다"),
                ("사용자는 운동 안 해요", "- 사용자는 매일 운동해요"),  # 운동을 하다 / 운동하다
                ("사용자는 운동을 안 해요", "- 사용자는 운동합니다"),
                ("사용자는 수영을 못해요", "- 사용자는 수영을 해요"),  # written together
                ("사용자는 회사에 안가요", "- 사용자는 회사에 가요"),
                ("사용자는 고기 안먹어요", "- 사용자는 고기 먹어요"),
                ("사용자는 Windows를 안 써요", "- 사용자는 Windows를 쓴다"),  # 쓰다: 써요 / 쓴다
                ("사용자는 만화를 안 봐요", "- 사용자는 만화를 본다"),
                ("사용자는 아이가 없어요", "- 사용자는 아이가 둘 있어요"),
                ("사용자는 그 앱이 필요없다", "- 사용자는 그 앱이 필요하다"),
                ("사용자는 수영을 할 수 없다", "- 사용자는 수영을 할 수 있다"),
                ("사용자는 커피를 안 마시고 차를 마신다", "- 사용자는 커피를 마시고 차를 안 마신다")):
            with self.subTest(fact):
                self.assertIsNotNone(dream.polarity_flip(fact, entry))
                self.assertIsNotNone(dream.polarity_flip(entry, fact))

    def test_said_the_same_way_is_no_flip(self):
        for fact, entry in (
                ("사용자는 커피를 안 마신다", "- 사용자는 커피를 마시지 않는다"),  # both negate, in two ways
                ("사용자는 커피를 마시지 않아요", "- 사용자는 커피를 마시지 않는다"),
                ("사용자는 커피를 안 마신다", "- 사용자는 차를 마신다"),  # of another thing
                ("사용자는 돈이 없다", "- 사용자는 돈이 있지 않다"),  # both say there is none (bot review of #78)
                ("사용자는 그 앱이 필요없다", "- 사용자는 그 앱이 필요하지 않다"),
                ("사용자는 커피를 마신다", "- 사용자는 커피를 안 마시는 친구를 만난다"),  # the friend does not drink it
                ("사용자는 커피를 마신다", "- 사용자는 커피를 마시지 않는 친구를 만난다"),
                ("사용자는 커피를 마신다", "- 사용자는 커피를 마실 수 없는 친구를 만난다"),
                ("사용자는 커피를 안 마시고 차를 마신다", "- 사용자는 차를 마신다"),
                ("페이지마다 광고가 있다", "- 페이지에 광고가 있다"),  # 페이지 + 마다 (every)
                ("사용자는 머지않아 서울로 이사한다", "- 사용자는 서울로 이사한다"),  # "soon"
                ("사용자는 영어 못지않게 한국어를 잘한다", "- 사용자는 한국어를 잘한다"),  # "no less than"
                ("사용자는 집 안 청소를 한다", "- 사용자는 집 청소를 한다"),  # 안: inside
                ("사용자는 커피뿐만 아니라 차도 마신다", "- 사용자는 커피를 마신다"),  # "not only"
                ("사용자는 커피밖에 안 마신다", "- 사용자는 커피를 마신다"),  # drinks only coffee
                ("사용자는 설탕 없이 커피를 마신다", "- 사용자는 커피를 마신다"),  # "without": a detail
                ("사용자는 버그를 없앴다", "- 사용자는 버그를 고쳤다"),  # 없애다: to remove
                ("사용자는 커피를 안 마신다", "- 사용자는 커피를 마신 적이 있지만 지금은 마시지 않는다"),  # both: not now
                ("사용자는 돈이 없어요", "- 사용자는 돈이 하나도 없어요"),  # both: none
                ("사용자는 돈이 없어요", "- 사용자는 돈이 없어서 시간이 있어도 쉰다"),
                ("사용자는 운전할 수 없어요", "- 사용자는 수영할 수 있어요"),  # another skill
                ("사용자는 커피를 안 마셔요", "- 사용자는 커피를 주문하고 물을 마셔요"),  # drinks water
                ("사용자는 커피를 안 마셔요", "- 사용자는 커피 대신 녹차를 마셔요"),  # "instead of"
                ("사용자는 고기를 안 먹어요", "- 사용자는 고기 냄새를 싫어하고 채소를 먹어요"),
                ("사용자는 서울에 안 살아요", "- 사용자는 서울에 사는 친구를 만나요"),  # the friend lives there
                ("사용자는 커피를 안 마신다", "- 사용자는 커피숍에서 마술 공연을 봤다"),
                ("사용자는 야근을 안 해요", "- 야근 수당은 한 달에 한 번 나온다"),  # 한: one
                ("이 프로젝트는 문제가 없어요", "- 사용자는 문제 해결을 좋아해요"),
                ("사용자는 고양이가 없어요", "- 사용자는 고양이 한 마리를 키우고 싶어요"),
                ("사용자는 학생이 아니에요", "- 사용자는 학생인 동생이 있어요"),
                ("이미지 말고 텍스트로 보낸다", "- 이미지 파일은 PNG로 저장한다"),  # a noun in 지
                ("사용자는 약을 먹지 않으면 안 된다", "- 사용자는 약을 먹는다"),  # has to take it
                ("사용자는 약을 먹지 않을 수 없다", "- 사용자는 약을 먹는다"),
                ("사용자는 약을 안 먹으면 안 돼요", "- 사용자는 약을 먹어요"),
                ("사용자는 커피를 마시지 않을 수가 없어요", "- 사용자는 커피를 마셔요"),
                ("사용자는 방 안 조명을 켠다", "- 사용자는 방 조명을 켠다"),
                ("사용자는 커피 아니면 차를 마신다", "- 사용자는 커피를 마신다"),  # "or"
                ("가지마 씨는 서울에 산다", "- 가지마 씨는 서울에 살아요"),  # a name
                ("사용자는 안경을 쓴다", "- 사용자는 안경을 쓴다")):
            with self.subTest(fact):
                self.assertIsNone(dream.polarity_flip(fact, entry))
                self.assertIsNone(dream.polarity_flip(entry, fact))

    def test_the_nightly_conflicts_name_both_sides(self):
        conflicts = dream.find_conflicts("사용자는 저녁 식사 후에 커피를 마시지 않는다", "- 사용자는 저녁 식사 후에 커피를 마신다")
        self.assertEqual([c["fact_negations"] for c in conflicts], [["마시지 않"]])
        self.assertEqual([c["memory_negations"] for c in conflicts], [[]])

    def test_a_negated_message_does_not_corroborate(self):
        fact = "사용자는 저녁 식사 후에 커피를 마신다"
        tokens = dream.sig_tokens(fact)
        negated = _message("사용자는 저녁 식사 후에 커피를 안 마신다")
        self.assertEqual(dream.corroborate(tokens, [negated])[0], 1)  # by its words alone it matches
        self.assertEqual(dream.corroborate(tokens, [negated], fact)[0], 0)
        plain = _message("사용자는 저녁 식사 후에 커피를 마셔요")
        self.assertEqual(dream.corroborate(tokens, [plain], fact)[0], 1)

    def test_a_long_message_is_read_in_linear_time(self):
        def spent(n):
            total = 0.0
            for unit in ("마시지 않고 ", "안 마신다 ", "가", "가지", "커피가 없", "커피가 "):
                text, other = "커피를 안 " + unit * (n // len(unit)), "차를 마셔요 " * (n // 7)
                best = float("inf")
                for _ in range(2):
                    start = time.perf_counter()
                    dream._negates_anything.__wrapped__(text)
                    dream._cjk_flips(dream._cjk_negated(text), other)
                    dream._ko_said.cache_clear()
                    best = min(best, time.perf_counter() - start)
                total += best
            return total
        small, large = spent(4_000), spent(32_000)
        self.assertTrue(large < 0.05 or large < small * 24, (small, large))


if __name__ == "__main__":
    unittest.main()
