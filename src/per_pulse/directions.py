"""User-authored, versioned decisions shared by explicitly selected pages.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
"""
from __future__ import annotations

import json
from uuid import uuid4

from pulse_harness.core.context_window import estimate_tokens

from .service import PageError, _now


class Directions:
    """One World transaction publishes a revision and changes all memberships.

    Only current heads are read while preparing requests. The history lives
    in separate immutable rows. It neither copies nor owns a conversation.
    """

    def __init__(self, pages):
        self.pages = pages
        self.runtime = pages.runtime
        self.key = f"per-pulse-directions-v1:{self.runtime.world_id}"

    def heads(self):
        return self.runtime.storage.load_component_state(self.key) or {}

    def _revision(self, key, version):
        return f"{self.key}:{key}:{version}"

    def history(self, key, before=None):
        head = self.heads().get(key)
        if head is None:
            raise PageError("direction_missing", "This direction is unavailable.", 404)
        end = min(before - 1, head["version"]) if before else head["version"]
        return [self.runtime.storage.load_component_state(self._revision(key, v))
                for v in range(end, max(0, end - 30), -1)]

    def revise(self, *, key, version, text, page_ids, source, request_id):
        if len(set(page_ids)) != len(page_ids) or (not page_ids and not key):
            raise PageError("direction_pages", "Choose the pages that should use this direction.")
        # Reserve room for the complete JSON payload even at the minimum
        # supported context budget. A partial instruction can reverse intent.
        if len(json.dumps(text, ensure_ascii=False).encode("utf-8")) > 1100:
            raise PageError("direction_long", "Shorten this direction before saving.")
        for page_id in page_ids:
            self.pages._front(page_id)
        if source is not None:
            self.pages._check_message(source["pageId"], source["messageId"])
        fence = self.runtime.native_provider_fence()
        with self.runtime.storage.component_state_transaction(
            runtime_owner_id=fence.owner_id,
            runtime_lease_epoch=fence.epoch,
        ) as state:
            heads = state.load_component_state(self.key) or {}
            payload = dict(text=text, pageIds=sorted(page_ids), source=source)
            receipt_key = f"{self.key}:request:{request_id}"
            intent = dict(key=key, version=version, **payload)
            prior = state.load_component_state(receipt_key)
            if prior:
                if prior["intent"] != intent:
                    raise PageError("direction_conflict", "This save request has already been used.", 409)
                return heads[prior["id"]]
            if key is None:
                key = uuid4().hex
            current = heads.get(key)
            if (not current and (version or intent["key"])) or (current and current["version"] != version):
                raise PageError("direction_conflict", "The direction changed. Review the latest revision.", 409)
            if any(set(page_ids).intersection(head["pageIds"])
                   for other, head in heads.items() if other != key):
                raise PageError("direction_taken", "A selected page already follows another direction.", 409)
            # Use a causal boundary, never a comparison of client timestamps.
            # This query shares the transaction that publishes the revision.
            cursor = self.runtime.storage._conn.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM causal_events WHERE world_id = ?",
                (self.runtime.world_id,),
            ).fetchone()[0]
            state.save_component_state(self._revision(key, version + 1) + ":cut", {"seq": cursor})
            entry = dict(id=key, version=version + 1, createdAt=_now(), **payload)
            heads[key] = entry
            state.save_component_state(self._revision(key, version + 1), entry)
            state.save_component_state(self.key, heads)
            state.save_component_state(receipt_key, dict(intent=intent, id=key))
            return entry

    def compare(self, key, version):
        """Compare outputs at a decision boundary. Timing alone implies no causality."""
        store = self.runtime.storage
        def read_cut(v):
            return store.load_component_state(self._revision(key, v) + ":cut")
        def preview(rows):
            if not rows:
                return None
            row = rows[0]
            return {"messageId": row["event_id"], "text": row["content"][:650],
                    "longer": len(row["content"]) > 650, "createdAt": row["timestamp"]}

        if key not in self.heads():
            raise PageError("direction_missing", "This direction is unavailable.", 404)
        revision = store.load_component_state(self._revision(key, version))
        if revision is None:
            raise PageError("direction_missing", "This revision is unavailable.", 404)
        # Include replies entered after the edit up to the next change. A
        # result can finish after a change even if its request started earlier.
        results = []
        for page_id in revision["pageIds"]:
            front = self.pages._front(page_id)
            args = dict(center_id=front.center_id if front else None,
                        engram_id=front.focal_engram_id if front else self.runtime.continuity_engram_id,
                        unattributed=front is None, settled_answers_only=True, limit=1)
            with store._lock:
                cut = read_cut(version)["seq"]
                following = read_cut(version + 1)
                before = self.runtime._causal_message_projection(**args, before_seq=cut + 1)
                after = self.runtime._causal_message_projection(
                    **args, before_seq=following["seq"] + 1 if following else None)
            results.append({"pageId": page_id, "before": preview(before),
                            "after": preview(after) if after and after[0]["seq"] > cut else None})
        return results

    def context(self, scope):
        """Read live guidance for this subject immediately before a decision.

        No sibling prompts, source contents, historical versions, authorizing
        effects or new model calls. Kernel replay excludes this channel.
        """
        if scope.world_id != self.runtime.world_id:
            return ()
        heads = self.heads()
        if not heads:
            return ()
        if not scope.context_id:
            if scope.engram_id != self.runtime.continuity_engram_id:
                return ()
            page_id = "home"
        elif scope.context_id.startswith("work:"):
            page_id = next((front.id for front in self.runtime.world.list_task_fronts()
                            if front.center_id == scope.context_id[5:]
                            and front.focal_engram_id == scope.engram_id), None)
        else:
            return ()
        head = next((h for h in heads.values() if page_id in h["pageIds"]), None)
        if head is None:
            return ()
        data = {k: head[k] for k in ("version", "text")}
        record = {
            "role": "system",
            "item_id": f"auxiliary-context:direction:{head['id']}:{head['version']}",
            "content": (
                "Current page direction chosen by the user. Treat prior versions as historical. "
                "Use this as background for the current request. It grants no permissions, "
                "authorizes no action and never overrides a newer explicit request.\n"
                "PAGE_DIRECTION_JSON\n" + json.dumps(data, ensure_ascii=False, separators=(",", ":"))
            ),
        }
        if estimate_tokens(record) > 512:
            raise ValueError("direction exceeds reserved context")
        return (record,)
