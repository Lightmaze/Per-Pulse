"""Explicit original-activity ratings condition future native local choices.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The existing Posture Journal owns ratings and withdrawal. The original
World ledger provides the exact purpose; there is no second memory store.
"""
from __future__ import annotations

from datetime import datetime
import json
import math

from .execution_preference import _distribution

_VALUES = {"useful": 1.0, "not_useful": -1.0, "harmful": -1.0}
_LIMIT = 32


def choose_weights(runtime, center_id, options, now):
    """Return a bounded tilt for the next sample, not a policy revision."""
    memory = getattr(runtime.harness, "posture_memory", None)
    if memory is None:
        return None
    maximum = max(o["weight"] for o in options)
    weights = {o["id"]: o["weight"] / maximum for o in options if o["weight"] > 0}
    if len(weights) < 2 or any(v / math.fsum(weights.values()) == 0 for v in weights.values()):
        return None
    candidates = [(o["id"], o["instruction"]) for o in options
                  if o["kind"] == "work" and o["weight"] > 0]
    if not candidates:
        return None
    subjects = sorted(memory._subjects(runtime.continuity_engram_id))
    context = "work:" + center_id if center_id is not None else ""
    marks = ",".join("?" for _ in subjects)
    pairs = " OR ".join(
        "(json_extract(root.metadata,'$.activity_selection.activity_id')=? AND root.content=?)"
        for _ in candidates)
    # A model may explicitly relate a visible rated experience to a new work
    # choice. This is a proposed applicability relation, not a new rating.
    # Exact matches retain precedence; never count the same root twice.
    references = {}
    for option in options:
        if (option["kind"] == "work" and option["weight"] > 0
                and "rated_experience_id" in option):
            references.setdefault(option["rated_experience_id"], []).append(option["id"])
    exact = {pair: pair[0] for pair in candidates}
    reference_marks = ",".join("?" for _ in references)
    link = "NULL"
    if references:
        # Expand only to the original roots named by the plan. The outer
        # evidence checks still have to prove that the linked example itself
        # is currently visible and rated. Other visible examples of that
        # root may carry a newer rating.
        pairs += (
            " OR root.id IN (SELECT json_extract(record,'$.source.situation_source.root_event_id')"
            " FROM posture_experiences WHERE world_id=? AND experience_id IN ("
            + reference_marks + "))"
        )
        link = ("CASE WHEN e.experience_id IN (" + reference_marks
                + ") THEN e.experience_id END")
    # Rank all eligible ratings for a matched root, not just the example
    # the model named. Multiple links to the same root do not multiply it.
    sql = """
        SELECT feedback, experience_id, root_id, original_instruction, first_link, last_link FROM (
          SELECT f.record AS feedback, e.experience_id, root.id AS root_id,
            root.content AS original_instruction,
            MIN(""" + link + """) OVER (PARTITION BY root.id) AS first_link,
            MAX(""" + link + """) OVER (PARTITION BY root.id) AS last_link,
            ROW_NUMBER() OVER (PARTITION BY root.id
              ORDER BY json_extract(f.record,'$.created_at') DESC,
                       f.position DESC, e.experience_id DESC) AS rank
          FROM posture_experiences e
          JOIN posture_experience_feedback f
            ON f.world_id=e.world_id AND f.experience_id=e.experience_id
          JOIN causal_events root
            ON root.id=json_extract(f.record,'$.source.result_activity_source.root_event_id')
          JOIN causal_events terminal
            ON terminal.id=json_extract(f.record,'$.source.result_activity_source.terminal_event_id')
          JOIN causal_events result
            ON result.id=json_extract(f.record,'$.source.result_message_id')
          WHERE e.world_id=? AND e.subject_id IN (""" + marks + """)
            AND e.active=1 AND (e.context_id=? OR e.scope='subject')
            AND json_extract(f.record,'$.source.activity_outcome')=1
            AND json_extract(f.record,'$.source.kind')='operator_report'
            AND json_extract(f.record,'$.source.relation')='source'
            AND json_extract(f.record,'$.source.report_scope')='result_only'
            AND json_extract(f.record,'$.source.result_execution_regime')='ordinary'
            AND json_extract(f.record,'$.verdict') IN ('useful','not_useful','harmful')
            AND json_extract(e.record,'$.source.source_message_id')=result.id
            AND json_extract(e.record,'$.source.situation_source.root_event_id')=root.id
            AND root.world_id=e.world_id AND terminal.world_id=e.world_id
            AND result.world_id=e.world_id
            AND root.engram_id=terminal.engram_id AND root.engram_id=result.engram_id
            AND root.center_id IS terminal.center_id AND root.center_id IS result.center_id
            AND root.center_id IS (CASE WHEN e.context_id='' THEN NULL ELSE substr(e.context_id,6) END)
            AND root.causal_id=terminal.causal_id AND root.causal_id=result.causal_id
            AND root.kind='spontaneous' AND root.source='self' AND root.domain='pulse'
            AND json_extract(root.metadata,'$.context_pulse')='intended_activity'
            AND root.idempotency_key=('intended-activity-v1:' || root.world_id || ':' ||
                 json_extract(f.record,'$.source.result_activity_source.activation_id'))
            AND terminal.status='settled' AND result.status='settled'
            AND result.kind='assistant_result' AND result.parent_event_id=terminal.id
            AND (""" + pairs + """)
        ) WHERE rank=1 AND ((""" + " OR ".join(
            "(json_extract(feedback,'$.source.result_activity_source.activity_id')=? AND original_instruction=?)"
            for _ in candidates) + """) OR (first_link IS NOT NULL AND first_link=last_link))
        ORDER BY json_extract(feedback,'$.created_at') DESC, root_id LIMIT ?
    """
    candidate_args = tuple(value for pair in candidates for value in pair)
    root_args = (runtime.world_id, *references) if references else ()
    args = (*references, *references, runtime.world_id, *subjects, context,
            *candidate_args, *root_args, *candidate_args, _LIMIT)
    with runtime.storage._lock:
        rows = runtime.storage._conn.execute(sql, args).fetchall()
    evidence = []
    linked = {}
    for raw, experience_id, root_id, instruction, first_link, last_link in rows:
        feedback = json.loads(raw)
        source = feedback["source"]["result_activity_source"]
        age = (now - datetime.fromisoformat(feedback["created_at"])).total_seconds()
        if age < 0:
            continue
        target = exact.get((source["activity_id"], instruction))
        if target is None:
            # A shared reference states applicability to a set, not a
            # preference between its members. Distinct example aliases
            # remain ambiguous; exact original choices take precedence.
            targets = references.get(first_link, []) if first_link == last_link else []
            if not targets or len(targets) == len(weights):
                continue
            linked[feedback["id"]] = {"match_kind": (
                                      "model_linked_experience" if len(targets) == 1
                                      else "model_linked_experience_set"),
                                      "source_activity_id": source["activity_id"],
                                      "applicability_experience_id": first_link}
        else:
            targets = [target]
        applicability = ({"action": targets[0]} if len(targets) == 1
                         else {"actions": tuple(targets)})
        evidence.append({"id": feedback["id"], **applicability,
                         "features": (1.0,), "value": _VALUES[feedback["verdict"]],
                         "age_seconds": age, "sources": [experience_id, root_id]})
    if not evidence:
        return None
    choice = _distribution(weights, (1.0,), evidence, max_candidates=16)
    return {"prior": {o["id"]: choice["prior"].get(o["id"], 0.0) for o in options},
            "probabilities": {o["id"]: choice["probabilities"].get(o["id"], 0.0) for o in options},
            "evidence": [{"feedback_id": x["id"], "experience_id": x["sources"][0],
                          "root_event_id": x["sources"][1],
                          **({"activity_ids": list(x["actions"])} if "actions" in x
                             else {"activity_id": x["action"]}),
                          **linked.get(x["id"], {})}
                         for x in choice["evidence"]],
            "kl": choice["kl"], "version": 1,
            "value_kind": "explicit_original_activity_result_rating"}
