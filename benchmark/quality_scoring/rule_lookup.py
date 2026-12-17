"""Rank applicable references for a bounded lookup in the published rule catalog."""

import argparse
import json
import re
from collections import Counter
from dataclasses import dataclass
from math import log
from pathlib import Path

STRATEGIES = (
    "title-overlap", "title-idf", "detail-bm25", "rank-fusion",
    "topic-first", "query-coverage", "phrase-match", "threshold",
)
STOP_WORDS = frozenset(
    "a an and are as at be by can do for from have in is it its of on or that the "
    "their they this to use was what when where which who will with you your".split()
)


@dataclass(frozen=True)
class Rule:
    id: str
    title: str
    detail: str
    topic: str


def words(text):
    return [word for word in re.findall(r"[a-z0-9]+", text.lower())
            if len(word) > 2 and word not in STOP_WORDS]


def read_rules(repository, language, ui=False):
    if language == "pseudo":
        raise ValueError("Provide the task's programming language")
    catalog = json.loads((repository / "tools/catalog.json").read_text(encoding="utf-8"))
    english = json.loads((repository / "tools/guide.en.json").read_text(encoding="utf-8"))
    return [
        Rule(rule_id, english[f"{rule_id}.title"]["en"], english[f"{rule_id}.A"]["en"],
             group["topic"])
        for group in catalog if group["language"] in {"pseudo", language}
        for rule_id in group["ids"] if ui or not rule_id.startswith("UI")
    ]


def inverse_frequency(documents):
    counts = Counter(word for document in documents for word in set(document))
    return {word: log(1 + (len(documents) - count + .5) / (count + .5))
            for word, count in counts.items()}


def term_scores(documents, query):
    frequency = inverse_frequency(documents)
    average = sum(map(len, documents)) / len(documents)
    scores = []
    for document in documents:
        counts = Counter(document)
        length_weight = 1.2 * (.25 + .75 * len(document) / average)
        scores.append(sum(frequency[word] * 2.2 * counts[word] / (counts[word] + length_weight)
                          for word in sorted(query & counts.keys())))
    return scores


def ranks(scores):
    ranked = sorted(range(len(scores)), key=lambda index: (-scores[index], index))
    return {index: rank for rank, index in enumerate(ranked, 1) if scores[index] > 0}


def select(rules, question, strategy, limit=2):
    if strategy not in STRATEGIES or limit < 0:
        raise ValueError("Unknown strategy or negative limit")
    if not rules or limit == 0:
        return []
    query_words = words(question)
    query = set(query_words)
    titles = [words(rule.title) for rule in rules]
    bodies = [words(f"{rule.title} {rule.detail}") for rule in rules]
    title_idf = inverse_frequency(titles)
    title_matches = [query & set(title) for title in titles]
    title_weight = [sum(title_idf[word] for word in sorted(matches)) for matches in title_matches]
    detail_scores = term_scores(bodies, query)
    if strategy == "title-overlap":
        scores = [len(matches) for matches in title_matches]
    elif strategy == "title-idf":
        scores = title_weight
    elif strategy == "detail-bm25":
        scores = detail_scores
    elif strategy == "rank-fusion":
        title_ranks, detail_ranks = ranks(title_weight), ranks(detail_scores)
        scores = [sum(1 / (10 + ranking[index]) for ranking in (title_ranks, detail_ranks)
                      if index in ranking) for index in range(len(rules))]
    elif strategy == "topic-first":
        topic_scores = {}
        for rule, score in zip(rules, detail_scores, strict=True):
            topic_scores[rule.topic] = max(topic_scores.get(rule.topic, 0), score)
        best_topic = max(topic_scores, key=topic_scores.get)
        scores = [score if rule.topic == best_topic else 0
                  for rule, score in zip(rules, detail_scores, strict=True)]
    elif strategy == "phrase-match":
        phrases = set(zip(query_words, query_words[1:]))
        scores = [title_weight[index] + 4 * len(phrases & set(zip(title, title[1:])))
                  for index, title in enumerate(titles)]
    elif strategy == "threshold":
        scores = [weight if len(matches) >= 2 else 0
                  for matches, weight in zip(title_matches, title_weight, strict=True)]
    else:
        selected = []
        uncovered = query.copy()
        frequency = inverse_frequency(bodies)
        matches = [set(body) for body in bodies]
        for _ in range(limit):
            scores = [
                sum(frequency[word] for word in sorted(uncovered & terms))
                for terms in matches
            ]
            best = max(range(len(rules)), key=lambda index: scores[index])
            if scores[best] == 0:
                break
            selected.append(rules[best])
            uncovered -= matches[best]
        return selected
    ordered = sorted(ranks(scores), key=lambda index: (-scores[index], rules[index].id))
    return [rules[index] for index in ordered[:limit]]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("language")
    parser.add_argument("strategy", choices=STRATEGIES)
    parser.add_argument("question")
    parser.add_argument("--ui", action="store_true")
    args = parser.parse_args()
    rules = read_rules(args.repository, args.language, args.ui)
    selected = select(rules, args.question, args.strategy)
    print(json.dumps([{"id": rule.id, "detail": rule.detail} for rule in selected],
                     indent=2))


if __name__ == "__main__":
    main()
