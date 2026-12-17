"""What the review of 3.15.0 found in the Korean polarity check (Antigravity), and pairs of everyday sentences written for
the same rules afterwards: what is denied of one thing says nothing of another, a form of the verb is the same verb."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills" / "dreaming" / "scripts"))
import dream  # noqa: E402

OPPOSITE = (
    ("사용자는 노션을 사용해요", "사용자는 노션 사용하지 않아요"),
    ("사용자는 운전한다", "사용자는 운전할 수 없다"),
    ("사용자는 내일 출근할 거예요", "사용자는 내일 출근하지 않는다"),
    ("사용자는 매운 음식을 먹는다", "사용자는 매운 음식을 먹을 수 없다"),
    ("사용자는 내일 고기를 먹을 거예요", "사용자는 내일 고기를 안 먹어요"),
    ("사용자는 고기를 먹어요", "저도 고기 안 먹어요"),
    ("사용자는 커피를 안 마셔요", "오늘도 커피 마셔요"),
    ("사용자는 포도를 먹어요", "사용자는 포도 안 먹어요"),
    ("사용자는 돈이 있어요", "사용자는 돈이 하나도 없어요"),
    ("사용자는 시간이 있어요", "사용자는 시간이 전혀 없어요"),
    ("사용자는 결제가 안 돼요", "사용자는 결제가 됩니다"),
    ("사용자는 결제가 되지 않는다", "사용자는 결제가 돼요"),
    ("이 앱은 오프라인에서 된다", "이 앱은 오프라인에서 안 돼요"),
    ("저는 회사에서 슬랙을 사용해요", "저는 이제 회사에서 슬랙 사용 안 해요"),
    ("사용자는 채식을 한다", "사용자는 채식을 안 한다"),
    ("사용자는 요가를 매일 해요", "사용자는 요가 안 해요"),
    ("사용자는 자전거를 탄다", "사용자는 자전거를 탈 수 없다"),
    ("사용자는 자전거를 탄다", "저는 자전거 못 타요"),
    ("사용자는 부산에 산다", "사용자는 부산에 살지 않는다"),
    ("사용자는 부산에 산다", "저는 이제 부산에 안 살아요"),
    ("사용자는 알레르기가 있다", "사용자는 알레르기가 전혀 없다"),
    ("사용자는 술을 마신다", "저는 술 안 마셔요"),
    ("사용자는 술을 마신다", "저는 술은 안 마셔요"),
    ("한국 겨울은 정말 추워요", "한국 겨울은 별로 안 추워요"),
    ("사용자는 책을 읽는다", "사용자는 책을 읽을 수 없다"),
    ("사용자는 영어를 할 수 있다", "사용자는 영어를 못 한다"),
    ("사용자는 매일 아침 조깅을 한다", "사용자는 조깅을 하지 않는다"),
    ("이 서버는 백업을 한다", "이 서버는 백업을 안 해요"),
    ("사용자는 비자가 필요하다", "사용자는 비자가 필요 없다"),
    ("사용자는 커피를 마신다", "사용자는 커피를 마시지 않지만 차는 마신다"),
    ("사용자는 음악을 들을 거예요", "사용자는 음악을 안 들어요"),
    ("사용자는 자주 운동해요", "사용자는 전혀 운동하지 않아요"),
    ("앱이 잘 돼요", "앱이 안 됩니다"),
    ("사용자는 담배를 피운다", "사용자는 담배도 안 피운다"),
    # a fact is told of «사용자», a message by «저» / «나» (bot review of 3.15.1)
    ("사용자는 매일 운동한다", "저는 매일 운동하지 않아요"),
    ("사용자는 운전한다", "나는 운전 안 해"),
    ("사용자는 매일 운동한다", "제가 요즘 운동을 안 해요"),
    ("사용자는 운전을 할 수 있다", "저는 운전 못 해요"),
    ("사용자는 매일 운동한다", "요즘 운동 안 해요"),
)
# another place, object or person; a state that is over; a condition
NOT_OPPOSITE = (
    ("사용자는 서울에 안 산다", "사용자는 부산에 산다"),
    ("사용자는 커피 안 마셔요", "사용자는 차 마셔요"),
    ("사용자는 서울에 거주한다", "사용자는 부산에 거주하지 않는다"),
    ("사용자는 영어 공부해요", "사용자는 일본어 공부하지 않아요"),
    ("사용자는 운전할 수 있어요", "사용자는 운전할 수 없는 친구를 돕는다"),
    ("사용자는 자동차가 있다", "사용자는 자동차가 없는 친구를 태워준다"),
    ("사용자는 개발자다", "사용자는 개발자가 아닌 친구와 일한다"),
    ("사용자는 커피를 마신다", "사용자는 커피를 안 마신 친구를 만난다"),
    ("사용자는 커피를 마신다", "사용자는 커피를 마시지 못한 친구를 만난다"),
    ("사용자는 운동을 포기하지 못한다", "사용자는 운동을 한다"),
    ("사용자는 요리를 배우지 못했다", "사용자는 요리를 한다"),
    ("저도 커피 안 마셔요", "저도 차 마셔요"),
    ("사용자는 오늘도 커피 안 마셔요", "사용자는 오늘도 차 마셔요"),
    ("사용자는 한국어 사전이 필요하다", "사용자는 한국어 번역이 필요없다"),
    ("사용자는 자동차가 없다", "사용자는 예전에 자동차가 있었지만 지금은 자동차가 없다"),
    ("사용자는 채식을 한다", "사용자는 운동을 안 한다"),
    ("사용자는 요가를 한다", "사용자는 수영을 못 한다"),
    ("사용자는 영어 공부를 한다", "사용자는 일본어 공부를 안 한다"),
    ("사용자는 부산에 산다", "사용자는 혼자 살지 않는다"),
    ("사용자는 술을 마신다", "사용자는 술 안 마시는 동생이 있다"),
    ("사용자는 술을 마신다", "사용자는 술을 안 마신 날에 운전한다"),
    ("사용자는 알레르기가 있다", "사용자는 알레르기가 없는 음식을 산다"),
    ("사용자는 비자가 필요하다", "사용자는 보험이 필요 없다"),
    ("사용자는 학생이다", "사용자는 예전에 학생이 아니었지만 지금은 학생이다"),
    ("사용자는 주말에 일한다", "사용자는 평일에 일하지 않는다"),
    ("사용자는 커피를 마신다", "사용자는 차를 마실 수 없다"),
    ("사용자는 회의를 한다", "사용자는 회의를 녹음하지 않는다"),
    ("사용자는 고기를 먹는다", "사용자는 생선을 먹을 수 없다"),
    ("사용자는 파이썬을 사용한다", "사용자는 자바를 사용하지 않는다"),
    ("저도 개를 키워요", "저도 고양이를 안 키워요"),
    ("사용자는 운동을 좋아한다", "사용자는 운동을 쉬지 못한다"),
    ("사용자는 매일 커피 마셔요", "사용자는 매일 우유 안 마셔요"),
    ("사용자는 약을 먹는다", "사용자는 약을 안 먹으면 아프다"),
)


def _message(content):
    return {"content": content, "tokens": dream.sig_tokens(content), "ts": 1.0, "day": "2026-10-01", "sid": "s1",
            "source": "telegram"}


class KoreanReviewTests(unittest.TestCase):
    def test_the_opposite_is_a_flip_both_ways(self):
        for one, other in OPPOSITE:
            for fact, entry in ((one, "- " + other), (other, "- " + one)):
                with self.subTest(fact=fact, entry=entry):
                    self.assertIsNotNone(dream.polarity_flip(fact, entry))

    def test_what_is_said_of_something_else_is_no_flip(self):
        for one, other in NOT_OPPOSITE:
            for fact, entry in ((one, "- " + other), (other, "- " + one)):
                with self.subTest(fact=fact, entry=entry):
                    self.assertIsNone(dream.polarity_flip(fact, entry))

    def test_a_message_is_counted_by_what_it_says(self):
        for fact, message, mentions in (
                ("사용자는 부산에 산다", "사용자는 서울에 안 살고 부산에 산다", 1),
                ("사용자는 매운 음식을 먹는다", "사용자는 매운 음식을 먹을 수 없어요", 0),
                ("이 앱은 오프라인에서 된다", "이 앱은 오프라인에서 안 돼요", 0),
                ("사용자는 노션을 사용한다", "사용자는 노션 사용하지 않아요", 0)):
            with self.subTest(message):
                tokens = dream.sig_tokens(fact)
                self.assertEqual(dream.corroborate(tokens, [_message(message)])[0], 1)  # by its words it matches
                self.assertEqual(dream.corroborate(tokens, [_message(message)], fact)[0], mentions)

    def test_the_report_names_what_is_not_done(self):
        self.assertEqual(dream.polarity_flip("사용자는 운동을 안 해요", "- 사용자는 매일 운동해요"), (["운동 안 해요"], []))


if __name__ == "__main__":
    unittest.main()
