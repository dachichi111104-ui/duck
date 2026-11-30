"""Kiểm thử luật hình học lật ngửa dùng chung (duckai_package/tools/flip_geometry.py)."""
import unittest

from duckai_package.tools.flip_geometry import (
    assign_legs_to_bodies,
    body_scale,
    classify_orientation,
    evaluate_flip,
)

BODY = (100.0, 100.0, 300.0, 400.0)  # w=200, h=300, tâm (200, 250) -> box DỌC (V)
BODY_H = (100.0, 100.0, 400.0, 300.0)  # w=300, h=200, tâm (250, 200) -> box NGANG (H)
BODY_S = (100.0, 100.0, 300.0, 280.0)  # w=200, h=180 -> gần vuông (S)


class FlipGeometryTests(unittest.TestCase):
    def test_no_legs_is_not_flipped(self):
        self.assertFalse(evaluate_flip(BODY, []).flipped)

    def test_normal_standing_legs_below_body(self):
        legs = [(170, 380, 200, 430), (200, 380, 230, 430)]  # 2 chân sát nhau, bên dưới
        v = evaluate_flip(BODY, legs)
        self.assertFalse(v.flipped, v.reason)

    def test_legs_above_body_is_y_rule(self):
        v = evaluate_flip(BODY, [(180, 60, 220, 120)])
        self.assertTrue(v.flipped)
        self.assertIn("y_rule", v.reason)

    def test_legs_flank_both_sides_of_body(self):
        # Video playback: chân trái lệch -0.6W, chân phải +0.4W (nhìn từ trên xuống, vịt ngửa bụng)
        legs = [(60, 330, 100, 420), (250, 300, 290, 420)]
        v = evaluate_flip(BODY, legs)
        self.assertTrue(v.flipped)
        self.assertIn("flank", v.reason)
        self.assertGreaterEqual(v.flank_span, 0.75)

    def test_two_legs_on_same_side_are_not_flank(self):
        legs = [(60, 330, 100, 420), (40, 300, 90, 420)]
        self.assertNotIn("flank", evaluate_flip(BODY, legs).reason)

    def test_narrow_stance_is_not_flank(self):
        legs = [(130, 330, 170, 420), (230, 330, 270, 420)]  # dx = -0.25 / +0.25 nhưng span chỉ 0.5W
        self.assertNotIn("flank", evaluate_flip(BODY, legs).reason)

    def test_two_legs_over_body_is_overlap(self):
        legs = [(150, 200, 200, 300), (210, 200, 260, 300)]
        v = evaluate_flip(BODY, legs)
        self.assertTrue(v.flipped)
        self.assertIn("overlap", v.reason)

    def test_single_leg_over_body_is_not_overlap(self):
        self.assertNotIn("overlap", evaluate_flip(BODY, [(150, 200, 200, 300)]).reason)


class OrientationTests(unittest.TestCase):
    def test_classify_orientation(self):
        self.assertEqual(classify_orientation(BODY), "V")
        self.assertEqual(classify_orientation(BODY_H), "H")
        self.assertEqual(classify_orientation(BODY_S), "S")
        self.assertEqual(evaluate_flip(BODY_H, []).orientation, "H")

    def test_horizontal_body_legs_above_is_y_rule(self):
        # Vịt nằm ngang nhìn nghiêng: chân chổng lên trời (cao hơn tâm thân) => lật
        v = evaluate_flip(BODY_H, [(230, 40, 270, 120)])
        self.assertTrue(v.flipped)
        self.assertIn("y_rule", v.reason)

    def test_horizontal_body_legs_below_is_normal(self):
        v = evaluate_flip(BODY_H, [(230, 280, 270, 340)])
        self.assertFalse(v.flipped, v.reason)

    def test_vertical_body_tail_legs_in_upper_half_is_not_y_rule(self):
        # Vịt dọc quay đầu xuống: chân ở đuôi (nửa trên box) là bình thường, KHÔNG được báo y_rule
        legs = [(185, 150, 215, 200)]  # tâm y = 175 < tâm thân 250 - 0.25*300 = 175 (sát ngưỡng cũ)
        v = evaluate_flip(BODY, [(185, 130, 215, 190)])
        self.assertFalse(v.flipped, v.reason)
        self.assertNotIn("y_rule", evaluate_flip(BODY, legs).reason)

    def test_horizontal_body_flank_on_vertical_axis(self):
        # Vịt ngang ngửa bụng nhìn từ trên: 1 chân phía trên, 1 chân phía dưới thân (2 bên theo trục Y)
        legs = [(230, 60, 270, 110), (230, 290, 270, 340)]
        v = evaluate_flip(BODY_H, legs)
        self.assertTrue(v.flipped)
        self.assertIn("flank", v.reason)

    def test_vertical_body_one_side_legs_protrude(self):
        # 2 chân cùng lòi ra bên trái thân dọc (không phải flank vì cùng 1 bên)
        legs = [(40, 250, 90, 330), (30, 300, 85, 380)]
        v = evaluate_flip(BODY, legs)
        self.assertTrue(v.flipped)
        self.assertIn("protrude", v.reason)
        self.assertEqual(v.protrude_legs, 2)

    def test_horizontal_body_has_no_protrude(self):
        legs = [(40, 150, 90, 230), (30, 170, 85, 250)]
        self.assertNotIn("protrude", evaluate_flip(BODY_H, legs).reason)

    def test_body_scale_is_orientation_neutral(self):
        self.assertAlmostEqual(body_scale(300, 100), body_scale(100, 300))


class LegAssignmentTests(unittest.TestCase):
    def test_leg_prefers_body_that_contains_it(self):
        # Chân (tâm 95,95) nằm TRONG thân A nhưng ở mép; thân B gần tâm hơn theo khoảng cách chuẩn hóa
        # (0.55 so với 0.90) mà không chứa chân. Luật cũ gán nhầm cho B; luật mới gán cho A.
        a = (0.0, 0.0, 100.0, 100.0)
        b = (-10.0, 45.0, 90.0, 145.0)
        asg = assign_legs_to_bodies([a, b], [(90.0, 90.0, 100.0, 100.0)])
        self.assertEqual(asg, [[0], []])

    def test_far_leg_not_assigned(self):
        asg = assign_legs_to_bodies([BODY], [(900, 900, 950, 950)])
        self.assertEqual(asg, [[]])

    def test_leg_near_body_assigned_by_normalized_distance(self):
        asg = assign_legs_to_bodies([BODY], [(40, 250, 90, 330)])
        self.assertEqual(asg, [[0]])


if __name__ == "__main__":
    unittest.main()
