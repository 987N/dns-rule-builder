import random

from dns_rule_builder.engine import _potential_overlap_pairs
from dns_rule_builder.provider_plan import _overlap


def test_index_matches_exhaustive_overlap_in_original_order():
    rng = random.Random(438)
    domains = ["example.com", "a.example.com", "b.a.example.com", "other.net",
               "net", "a.other.net", "example.org", "com", "x.com", "xcom"]
    for _ in range(200):
        rules = [{"domain": rng.choice(domains), "match_type": rng.choice(["EXACT", "SUFFIX"])}
                 for _ in range(rng.randrange(1, 45))]
        expected = [(i, j) for i in range(len(rules)) for j in range(i + 1, len(rules))
                    if _overlap(rules[i], rules[j])]
        assert list(_potential_overlap_pairs(rules)) == expected


def test_index_falls_back_for_legacy_or_malformed_types():
    rules = [{"domain": "example.com", "match_type": "EXACT"},
             {"domain": "other.net", "match_type": "LEGACY"},
             {"domain": "x.net", "match_type": []}]
    assert list(_potential_overlap_pairs(rules)) == [(0, 1), (0, 2), (1, 2)]


def test_disjoint_rules_do_not_generate_pairs():
    rules = [{"domain": f"host{i}.example", "match_type": "EXACT"} for i in range(5000)]
    assert list(_potential_overlap_pairs(rules)) == []
