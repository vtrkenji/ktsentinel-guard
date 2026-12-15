from sentinel_guard.person import person_boxes, presence_person

PERSON = 15
CAR = 7
CAT = 8
BIRD = 3


def test_standing_person_is_kept():
    boxes = person_boxes([(PERSON, 0.8, 0.4, 0.2, 0.55, 0.9)], 0.5)
    assert len(boxes) == 1
    assert boxes[0][3] > boxes[0][2]


def test_wide_box_labeled_person_is_a_car():
    assert person_boxes([(PERSON, 0.9, 0.1, 0.4, 0.9, 0.7)], 0.5) == []


def test_person_on_top_of_a_stronger_car_is_dropped():
    car = (CAR, 0.85, 0.2, 0.45, 0.8, 0.75)
    person = (PERSON, 0.7, 0.35, 0.4, 0.5, 0.8)
    assert person_boxes([car, person], 0.5) == []


def test_cat_labeled_as_person_is_dropped():
    cat = (CAT, 0.5, 0.4, 0.5, 0.7, 0.85)
    person = (PERSON, 0.72, 0.42, 0.48, 0.68, 0.9)
    assert person_boxes([cat, person], 0.5) == []


def test_bird_overlapping_a_person_box_is_dropped():
    bird = (BIRD, 0.4, 0.4, 0.3, 0.55, 0.7)
    person = (PERSON, 0.65, 0.42, 0.28, 0.58, 0.75)
    assert person_boxes([bird, person], 0.5) == []


def test_bird_does_not_count_as_presence():
    bird = (0.4, 0.3, 0.06, 0.08)
    assert not presence_person(bird, (0.38, 0.28, 0.1, 0.12))


def test_person_on_the_balcony_counts():
    person = (0.35, 0.2, 0.2, 0.55)
    motion = (0.3, 0.15, 0.3, 0.65)
    assert presence_person(person, motion)


def test_shadow_away_from_the_motion_does_not_count():
    ghost = (0.05, 0.05, 0.12, 0.4)
    motion = (0.6, 0.5, 0.3, 0.2)
    assert not presence_person(ghost, motion)


def test_person_beside_a_car_is_kept():
    car = (CAR, 0.9, 0.0, 0.5, 0.4, 0.8)
    person = (PERSON, 0.8, 0.7, 0.2, 0.85, 0.95)
    boxes = person_boxes([car, person], 0.5)
    assert len(boxes) == 1
    assert boxes[0][0] == 0.7
