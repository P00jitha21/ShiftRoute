from backend.optimiser.roster import Person, propose


def person(token, area, protected, current):
    return Person(token, area, protected, "Voice", current,
                  frozenset({"US1", "NIGHT"}), True)


def test_neighbours_are_grouped_without_losing_coverage():
    people = [person("W", "A", True, "US1"),
              person("M1", "A", False, "NIGHT"),
              person("M2", "B", False, "US1")]
    changes = propose(people, {"US1": ["w1"], "NIGHT": ["w2"]})
    assert changes == {"M1": "US1", "M2": "NIGHT"}