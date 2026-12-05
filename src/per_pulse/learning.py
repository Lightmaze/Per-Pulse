"""Page-scoped management of attributed posture experience.

Copyright 2026 Lightmaze Contributors. Licensed under Apache-2.0.
The World owns the journal. This HTTP projection cannot invent a native turn,
source message, user correction, or evidence of improved model behavior.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pulse_harness.core.errors import RedactionRequired, ScopeConflict
from pulse_system.service.posture import experience_content_fields

from .service import PageError


class PageLearning:
    def __init__(self, pages):
        self.pages = pages

    @property
    def enabled(self):
        return self.pages.runtime.harness.posture_memory is not None

    def _memory(self):
        memory = self.pages.runtime.harness.posture_memory
        if memory is None:
            raise PageError("posture_disabled", "Start Per Pulse with --posture to use experience learning.", 409)
        return memory

    def _context(self, page_id):
        front = self.pages._front(page_id)
        return "work:" + front.center_id if front else ""

    def _subject(self, page_id):
        front = self.pages._front(page_id)
        return front.focal_engram_id if front else self.pages.runtime.continuity_engram_id

    def _owned(self, page_id, experience_id):
        memory = self._memory()
        context_id = self._context(page_id)
        try:
            record = memory.get_experience(experience_id)
        except ValueError:
            raise PageError("experience_not_found", "This experience does not exist.", 404) from None
        if (not memory.owns_subject(self._subject(page_id), record["subject_id"])
                or record["context_id"] != context_id):
            raise PageError("experience_not_found", "Edit this experience from its source page.", 404)
        return memory, record

    def source_status(self, page_id, *, origin=None):
        """Read the current source revision for a Work created from an experience.

        Its first task is immutable history. The current source may have been
        revised, paused, or kept local since then; report that difference
        without silently rewriting the Work or admitting a new model turn.
        """
        if origin is None:
            origin = self.pages._state["origins"].get(page_id, {})
        experience_id = origin.get("experienceId")
        revision = origin.get("experienceRevision")
        if not isinstance(experience_id, str) or type(revision) is not int:
            return None
        result = {"id": experience_id, "revision": revision,
                  "status": "unavailable", "currentRevision": None}
        source_page = origin.get("pageId")
        if not isinstance(source_page, str):
            return result
        try:
            _, record = self._owned(source_page, experience_id)
        except PageError:
            return result
        result["currentRevision"] = record["revision"]
        if not record["active"] or record["scope"] != "subject":
            result["status"] = "withdrawn"
        elif record["revision"] != revision:
            result["status"] = "revised"
        else:
            result["status"] = "current"
        return result

    def _selected_message_source(self, work_id, origin, state):
        """Recover the user's exact selected opening source from native history.

        The source pointer and origin binding are persisted in the existing
        World page state; the selected text remains solely in the original
        admitted Work input. No independent memory copy is created.
        """
        from .page_source import source_presentation

        initial_id = origin.get("initialMessageId")
        source_page = origin.get("pageId")
        source_id = origin.get("messageId")
        if not all(isinstance(v, str) and v for v in
                   (initial_id, source_page, source_id)):
            return None
        binding = state.get("messageOrigins", {}).get(initial_id)
        if (not isinstance(binding, dict)
                or binding.get("pageId") != source_page
                or binding.get("messageId") != source_id):
            return None
        try:
            self.pages._check_message(source_page, source_id)
            rows = self.pages._rows(work_id, limit=1, event_id=initial_id)
        except PageError:
            return None
        if len(rows) != 1 or rows[0].get("role") != "user":
            return None
        selected = source_presentation(rows[0]["content"], binding)
        if selected is None:
            return None
        return {
            "kind": "selected_message", "id": initial_id, "workId": work_id,
            "sourcePageId": source_page, "sourceMessageId": source_id,
            "role": selected["role"], "edited": selected["edited"],
            "excerpt": selected["excerpt"], "instruction": selected["instruction"],
        }

    def _saved_opening_in_predecessor(self, scope, front, origin):
        """Recognize the actual opening of a saved-source Work across succession.

        Older Worlds have no initialMessageId for saved experiences. Their
        first user input is still in the native causal ledger. Read at most
        one input per committed predecessor, never the rest of the history.
        """
        subject = getattr(scope, "engram_id", None)
        if subject is None:
            return False
        runtime = self.pages.runtime
        ledger = runtime.causal_ledger
        predecessors = ledger.committed_history_lineage(runtime.world_id, subject)[1:]
        if not predecessors:
            return False
        initial_id = origin.get("initialMessageId")
        if isinstance(initial_id, str):
            opening = ledger.get_event(initial_id)
            return bool(opening is not None
                        and opening.world_id == runtime.world_id
                        and opening.center_id == front.center_id
                        and opening.engram_id in predecessors)
        # Compatibility with saved-source Works created before the opening
        # pointer was recorded. The first input must contain the exact
        # selected experience envelope, not a later mention of its ID.
        for predecessor in reversed(predecessors):
            events = ledger.list_events(
                world_id=runtime.world_id, engram_id=predecessor,
                center_id=front.center_id, kind="stimulus", source="user", limit=1,
            )
            if not events:
                continue
            _, _, envelope = (events[0].content or "").partition("\n")
            marker, _, payload = envelope.partition("\n")
            if marker not in {"WEB_EXPERIENCE_JSON", "READING_EXPERIENCE_JSON",
                              "COMMAND_EXPERIENCE_JSON", "LESSON_EXPERIENCE_JSON",
                              "RESULT_EXPERIENCE_JSON"}:
                return False
            try:
                packet, _ = json.JSONDecoder().raw_decode(payload)
            except ValueError:
                return False
            return (isinstance(packet, dict)
                    and packet.get("id") == origin["experienceId"]
                    and packet.get("revision") == origin["experienceRevision"])
        return False

    def decision_source(self, scope):
        """Get host-verified source status for the next native Work decision.

        Read the persisted World origin rather than a UI snapshot. A later
        correction can change while this Work is open; the original user
        message and earlier action receipts stay historical. No journal-wide
        scan is needed: only this Work's explicitly selected experience is read.
        """
        runtime = self.pages.runtime
        if (scope.world_id != runtime.world_id
                or not scope.context_id.startswith("work:")):
            return None
        center_id = scope.context_id.removeprefix("work:")
        front = next((front for front in runtime.world.list_task_fronts()
                      if front.center_id == center_id), None)
        if front is None:
            return None
        state = runtime.storage.load_component_state(self.pages._state_key) or {}
        origin = state.get("origins", {}).get(front.id, {})
        status = self.source_status(front.id, origin=origin)
        if status is None:
            selected = self._selected_message_source(front.id, origin, state)
            if selected is not None:
                opening = runtime.causal_ledger.get_event(selected["id"])
                subject = getattr(scope, "engram_id", None)
                if (opening is not None and subject is not None
                        and opening.engram_id != subject
                        and opening.engram_id in runtime.causal_ledger.committed_history_lineage(
                            runtime.world_id, subject)):
                    # A successor has a fresh native transcript. It may never
                    # emit a window-omission marker for this original opening.
                    selected["openingInPredecessor"] = True
            return selected
        if status["status"] in {"current", "revised"}:
            try:
                current = self.selected_saved_observation(
                    origin["pageId"], status["id"])
            except (KeyError, PageError):
                # Source permissions may have changed between the two reads.
                # Never reconstruct a current lesson from old Work history.
                status["status"] = "unavailable"
            else:
                if current["revision"] == status["currentRevision"]:
                    status["selected"] = current
                    if (status["status"] == "current"
                            and self._saved_opening_in_predecessor(scope, front, origin)):
                        status["openingInPredecessor"] = True
                else:
                    status["status"] = "unavailable"
        return status

    def selected_saved_observation(self, page_id, experience_id):
        """Resolve an explicitly selected experience from its source Work.

        Native observations retain their delivered receipt; a correction
        retains its host-verified earlier result and later user follow-up.
        Only the selected abstraction travels, not private source history.
        """
        _, record = self._owned(page_id, experience_id)
        source = record.get("source") or {}
        kind = source.get("kind")
        # The file/command bytes and delivered receipts are genuine native
        # observations even when their *selector* was a test model. Preserve
        # that distinction in the later task instead of promoting a fixture to
        # an observed model decision or making the selected passage unusable.
        # Both a person's selected correction and a native model-retained
        # correction have original result and user-follow-up authority.
        # Selecting one for a new Work does not replay either original message,
        # or promote a synthetic model result into an observed outcome.
        correction = (source.get("capture_kind") == "operator_selected_correction"
                      or source.get("interpretation") == "model_proposed_lesson_from_user_followup")
        if (record["active"] and record["scope"] == "subject"
                and record.get("representation", "lesson") == "lesson" and correction):
            return {key: deepcopy(record[key]) for key in (
                "id", "revision", "title", "lesson", "conditions",
                "counterexamples", "shift", "record_type",
            )} | {"source_kind": "native_correction_lesson"}
        # A reply explicitly retained by the person is useful as historical
        # material, including a background answer. Keep its evidence class
        # distinct from a verified file/web observation or a successful lesson.
        result_example = (
            source.get("capture_kind") == "operator_selected_example"
            and ((record.get("record_type") == "observed_episode"
                  and kind in {"native_result_example", "native_user_followup"})
                 or (record.get("record_type") == "constructed_fixture"
                     and kind == "synthetic_runtime_observation"
                     and source.get("provider_evidence_class") in {"TEST_DOUBLE", "EXPLICIT_MOCK"}))
        )
        if (record["active"] and record["scope"] == "subject"
                and record.get("representation") == "example" and result_example):
            return {key: deepcopy(record[key]) for key in (
                "id", "revision", "title", "excerpt", "note", "record_type",
            )} | {"source_kind": "native_result_example",
                  "provider_evidence_class": source.get("provider_evidence_class", "UNKNOWN"),
                  **({"execution_regime": "replay"}
                     if source.get("execution_regime") == "replay" else {})}
        fixture_selector = (
            record.get("record_type") == "constructed_fixture"
            and kind in {"native_reading_example", "native_command_example"}
            and source.get("selector_evidence_class") in {"TEST_DOUBLE", "EXPLICIT_MOCK"}
        )
        if (not record["active"] or record["scope"] != "subject"
                or record.get("representation") != "example"
                or not (record.get("record_type") == "observed_episode" or fixture_selector)
                or kind not in {"native_web_example", "native_reading_example", "native_command_example"}
                or (kind == "native_web_example"
                    and source.get("capture_kind") != "operator_selected_web_example")):
            raise PageError("web_experience_unavailable",
                            "Choose an active, shared, saved experience from its source Work.", 422)
        selected = {**{key: record[key] for key in ("id", "revision", "title", "excerpt", "note")},
                    "source_kind": kind}
        if fixture_selector:
            selected["record_type"] = "constructed_fixture"
            selected["selector_evidence_class"] = source["selector_evidence_class"]
        return selected

    @staticmethod
    def _invalid(error):
        if isinstance(error, RedactionRequired):
            return PageError("invalid_experience", "A credential cannot be saved as experience. Remove it and try again.", 422)
        message = str(error)
        if "revision conflict" in message:
            return PageError("experience_revision_conflict", "This experience changed. Refresh it before saving.", 409)
        return PageError("invalid_experience", message, 422)

    def _encounter_sources(self, record, source_page):
        """Project verified attachment envelopes without rewriting the episode.

        Only an exact retained field matched to its original native message
        can hide a file-reference footer. Bounded or altered fields stay literal.
        This metadata is local to the source page, like the encounter itself.
        """
        encounter = record["encounter"]
        if not source_page or not any("[Attached workspace materials]\n" in value for value in encounter.values()):
            return {}
        from pulse_system.service.native_posture import _settled_result

        source = record.get("source", {})
        original_id = source.get("source_message_id")
        if not isinstance(original_id, str) or not original_id:
            return {}
        try:
            original, _ = _settled_result(self.pages.runtime, self._subject(source_page),
                self._context(source_page), original_id)
        except ScopeConflict:
            return {}
        fields = {"situation": original.parent_event_id, "action": original.id,
                  "outcome": source.get("feedback_message_id")}
        result = {}
        for field, message_id in fields.items():
            if not isinstance(message_id, str) or not message_id or field not in encounter:
                continue
            rows = self.pages._rows(source_page, limit=1, event_id=message_id)
            if not rows or rows[0]["content"] != encounter[field]:
                continue
            projection = self.pages.materials.message(source_page, rows[0])
            if projection["materials"]:
                result[field] = {"pageId": source_page, "messageId": message_id, **projection}
        return result

    def _feedback_source(self, entry, source_page):
        """Link exact native feedback without treating an authored report as a message."""
        source = entry.get("source", {})
        if (not source_page or source.get("kind") not in {
                "model_interpreted_user_revision", "model_interpreted_user_feedback"}
                or source.get("world_id") != self.pages.runtime.world_id
                or source.get("context_id") != self._context(source_page)
                or source.get("bounded_evidence") is not False):
            return None
        message_id = source.get("feedback_message_id")
        if not isinstance(message_id, str) or not message_id:
            return None
        from pulse_system.core.types import CausalEventKind, CausalEventSource
        from pulse_system.service.native_posture import _context_message

        try:
            event = _context_message(self.pages.runtime, self._subject(source_page),
                                     self._context(source_page), message_id)
        except ScopeConflict:
            return None
        if (event.kind is not CausalEventKind.STIMULUS or event.source is not CausalEventSource.USER
                or event.engram_id != source.get("feedback_subject_id")
                or event.content != entry.get("evidence")):
            return None
        rows = self.pages._rows(source_page, limit=1, event_id=message_id)
        if not rows or rows[0]["content"] != entry["evidence"]:
            return None
        return {"pageId": source_page, "messageId": message_id,
                **self.pages.materials.message(source_page, rows[0])}

    def _public(self, record, context_id, viewer_page_id):
        local = record["context_id"] == context_id
        result = {key: deepcopy(record[key]) for key in (
            "id", "revision", "scope", "active", "record_type", "created_at", "updated_at",
            *experience_content_fields(record),
        )}
        result["representation"] = record.get("representation", "lesson")
        source_context = record["context_id"]
        source_page = "home" if not source_context else None
        if source_context.startswith("work:"):
            source_page = next((front["id"] for front in self.pages.runtime.list_task_fronts()
                                if front["center_id"] == source_context.removeprefix("work:")), None)
        result.update(canEdit=local, canReport=local or (record["scope"] == "subject" and record["active"]), sourcePageId=source_page)
        # Shared experiences expose only the original message anchors so the
        # reader can inspect their provenance without copying the raw episode.
        source = record.get("source", {})
        result["activityOutcomeEligible"] = bool(local and record["active"]
            and record.get("representation") == "example"
            and source.get("capture_kind") == "operator_selected_example"
            and source.get("situation_source", {}).get("representation") == "native_intended_activity"
            and source.get("execution_regime") == "ordinary")
        reading = source.get("kind") == "native_reading_example"
        command = source.get("kind") == "native_command_example"
        web = source.get("kind") == "native_web_example"
        if reading:
            result["sourceKind"] = "reading"
            if local:
                result["readingSource"] = {
                    "path": source["reading_source"]["path"],
                    "digest": source["reading_source"]["digest"],
                    "receiptId": source["reading_receipt_id"],
                    "observedAt": source["observed_at"],
                }
        if command:
            result["sourceKind"] = "command"
            observed = source["command_observation"]
            result["commandSource"] = {"stream": observed["stream"], "exitCode": observed["exit_code"],
                                       "captureComplete": observed["capture_complete"]}
        if web:
            result["sourceKind"] = "web"
            if local:
                observed = source["web_source"]
                result["webSource"] = {
                    "url": observed["url"], "title": observed["title"],
                    "fetchedAt": observed["fetched_at"],
                    "digest": observed["observation_sha256"],
                    "truncated": observed["truncated"],
                    "receiptId": source["web_receipt_id"],
                }
        if reading or command or web:
            # Navigation points to the actual reading turn's final reply. It
            # does not claim that the selected material came from that reply.
            turn = self.pages.runtime.causal_ledger.get_turn_for_world(
                source["original_turn_id"], self.pages.runtime.world_id)
            if source_page and turn and turn.result_event_id:
                from pulse_system.service.native_posture import _settled_result
                try:
                    original, _ = _settled_result(self.pages.runtime, self._subject(source_page),
                                                  source_context, turn.result_event_id)
                    result["sourceAnchor"] = {"resultMessageId": original.id}
                except ScopeConflict:
                    pass
        result["sourceRegime"] = "replay" if source.get("execution_regime") == "replay" else None
        if source_page is not None and isinstance(source, dict):
            original, correction = source.get("source_message_id"), source.get("feedback_message_id")
            if isinstance(original, str) and original:
                result["sourceAnchor"] = {"resultMessageId": original}
                if isinstance(correction, str) and correction:
                    result["sourceAnchor"]["feedbackMessageId"] = correction
        # Cross-page transfer contains the lesson abstraction or selected
        # example passage/note. The original encounter and raw feedback stay
        # behind navigation to the source.
        if local:
            result["encounter"] = deepcopy(record["encounter"])
            result["source"] = deepcopy(record["source"])
            if "revision_source" in record:
                actor = record["revision_source"]
                result["revisionSource"] = deepcopy(actor)
                turn = self.pages.runtime.causal_ledger.get_turn_for_world(
                    actor.get("learning_turn_id", ""), self.pages.runtime.world_id)
                if turn and turn.result_event_id:
                    result["revisionSource"]["resultMessageId"] = turn.result_event_id
            result["feedback"] = deepcopy(record["feedback"])
            for entry in result["feedback"]:
                evidence_source = self._feedback_source(entry, source_page)
                if evidence_source:
                    entry["evidenceSource"] = evidence_source
            sources = self._encounter_sources(record, source_page)
            if sources:
                result["encounterSources"] = sources
        else:
            # The receiving Work can inspect the outcome reports it actually
            # authored, including after withdrawal and restart. Never expose
            # the source encounter, source-only revisions, or other receivers'
            # evidence merely because the lesson was shared.
            own_reports = []
            for entry in record["feedback"]:
                origin = entry.get("source", {})
                if (origin.get("kind") != "operator_report"
                        or origin.get("relation") != "shared_recipient"
                        or origin.get("page_id") != viewer_page_id):
                    continue
                report_source = {"kind": "operator_report", "page_id": viewer_page_id,
                                 "relation": "shared_recipient"}
                # Native result anchors were verified when the report was
                # accepted. Only fields used to open this Work's own result
                # are projected, not the source turn or full result digest.
                for key in ("result_message_id", "result_evidence_class", "result_execution_regime",
                            "report_scope", "result_offered_revisions"):
                    if key in origin:
                        report_source[key] = origin[key]
                own_reports.append({
                    "verdict": entry["verdict"], "evidence": entry["evidence"],
                    "source": report_source,
                })
            if own_reports:
                result["feedback"] = own_reports
        return result

    def view(self, page_id):
        with self.pages._lock:
            context_id = self._context(page_id)
            if not self.enabled:
                return {"enabled": False, "experiences": []}
            records = self._memory().list_experiences(
                subject_id=self._subject(page_id),
                context_id=context_id, include_inactive=True,
            )
            # The source Work can inspect and restore its own inactive history.
            # A withdrawn shared lesson must not remain discoverable from every
            # unrelated Work merely because this projection includes inactive
            # records. A former recipient may still inspect feedback it actually
            # authored, even after the source withdraws the lesson.
            def visible(record):
                if record["context_id"] == context_id or record["active"]:
                    return True
                return any(
                    isinstance(entry.get("source"), dict)
                    and entry["source"].get("kind") == "operator_report"
                    and entry["source"].get("relation") == "shared_recipient"
                    and entry["source"].get("page_id") == page_id
                    for entry in record.get("feedback", [])
                )

            return {"enabled": True, "experiences": [
                self._public(record, context_id, page_id)
                for record in records if visible(record)
            ]}

    def create(self, page_id, data):
        from pulse_system.service.native_posture import capture_encounter

        with self.pages._lock:
            memory = self._memory()
            context_id = self._context(page_id)
            subject_id = self._subject(page_id)
            self.pages._check_message(page_id, data["sourceMessageId"])
            self.pages._check_message(page_id, data["feedbackMessageId"])
            try:
                captured = capture_encounter(
                    self.pages.runtime, subject_id, context_id,
                    data["sourceMessageId"], data["feedbackMessageId"],
                )
                record = memory.add_experience(
                    subject_id=subject_id, context_id=context_id,
                    **{key: data[key] for key in ("title", "lesson", "conditions", "counterexamples", "shift", "scope")},
                    encounter=captured["encounter"],
                    source={**captured["source"], "capture_kind": "operator_selected_correction"},
                    record_type=captured["record_type"],
                )
            except (ValueError, RedactionRequired) as error:
                raise self._invalid(error) from error
            except ScopeConflict as error:
                raise PageError("invalid_experience_source", str(error), 422) from error
            return {"experience": self._public(record, context_id, page_id)}

    def create_example(self, page_id, data):
        from pulse_system.service.native_posture import capture_example

        with self.pages._lock:
            memory = self._memory()
            context_id, subject_id = self._context(page_id), self._subject(page_id)
            self.pages._check_message(page_id, data["sourceMessageId"])
            if data.get("feedbackMessageId") is not None:
                self.pages._check_message(page_id, data["feedbackMessageId"])
            try:
                captured = capture_example(
                    self.pages.runtime, subject_id, context_id, data["sourceMessageId"],
                    data["excerpt"], data.get("feedbackMessageId"),
                )
                record = memory.add_experience(
                    subject_id=subject_id, context_id=context_id, representation="example",
                    title=data["title"], excerpt=data["excerpt"], note=data.get("note", ""),
                    encounter=captured["encounter"],
                    source={**captured["source"], "capture_kind": "operator_selected_example"},
                    record_type=captured["record_type"], scope="subject",
                )
            except (ValueError, RedactionRequired) as error:
                raise self._invalid(error) from error
            except ScopeConflict as error:
                raise PageError("invalid_experience_source", str(error), 422) from error
            return {"experience": self._public(record, context_id, page_id)}

    def create_web_example(self, page_id, data):
        """Keep an operator-selected exact passage from an existing native web receipt.

        The user chooses the passage after inspecting a saved observation. The
        host validates the original delivered action in this Work's history,
        and the same World/Posture journal makes the selected passage available
        to later Works. This does not fetch the URL or run a model.
        """
        from pulse_system.service.web_experience import capture_web_example

        with self.pages._lock:
            memory = self._memory()
            context_id, subject_id = self._context(page_id), self._subject(page_id)
            scope = self.pages.execution._scope(page_id)
            try:
                captured = capture_web_example(
                    self.pages.runtime, scope, data["receiptId"], data["excerpt"])
                record = memory.add_experience(
                    subject_id=subject_id, context_id=context_id, representation="example",
                    title=data["title"], excerpt=data["excerpt"], note=data.get("note", ""),
                    encounter=captured["encounter"],
                    source={**captured["source"], "capture_kind": "operator_selected_web_example"},
                    record_type=captured["record_type"], scope="subject",
                )
            except (ValueError, RedactionRequired) as error:
                raise self._invalid(error) from error
            except ScopeConflict as error:
                raise PageError("invalid_experience_source", str(error), 422) from error
            return {"experience": self._public(record, context_id, page_id)}

    def revise(self, page_id, experience_id, revision, changes, evidence=None):
        with self.pages._lock:
            memory, record = self._owned(page_id, experience_id)
            # A described correction may alter the lesson, not silently change
            # scope or activation. The report is not invented native feedback.
            if evidence is not None and (
                not isinstance(changes, dict) or not changes
                or set(changes) - {"title", "lesson", "conditions", "counterexamples", "shift", "note"}
            ):
                raise PageError("invalid_experience", "A sourced refinement can only change experience content.", 422)
            try:
                if evidence is None:
                    updated = memory.revise_experience(
                        experience_id, expected_revision=revision, changes=changes,
                    )
                else:
                    updated = memory.revise_from_feedback(
                        experience_id, expected_revision=revision, changes=changes,
                        evidence=evidence,
                        source={"kind": "operator_described_refinement", "page_id": page_id,
                                "experience_id": experience_id},
                    )
            except (ValueError, RedactionRequired) as error:
                raise self._invalid(error) from error
            return {"experience": self._public(updated, record["context_id"], page_id)}

    def feedback(self, page_id, experience_id, revision, verdict, evidence, *,
                 result_message_id=None, result_only=False, activity_outcome=False):
        """Let a receiving Work report an outcome of shared guidance.

        Editing and sharing remain source-Work-only. A recipient can only rate
        an active, explicitly shared lesson of the same continuing subject.
        The rating is attributed operator testimony, not a verified native
        result or a claim that the lesson caused the outcome.
        """
        with self.pages._lock:
            memory = self._memory()
            context_id = self._context(page_id)
            try:
                record = memory.get_experience(experience_id)
            except ValueError:
                raise PageError("experience_not_found", "This experience does not exist.", 404) from None
            local = record["context_id"] == context_id
            if (not memory.owns_subject(self._subject(page_id), record["subject_id"])
                    or not local and (record["scope"] != "subject" or not record["active"])):
                raise PageError("experience_not_found",
                                "This experience is not available for feedback from this page.", 404)
            source = {"kind": "operator_report", "page_id": page_id,
                      "relation": "source" if local else "shared_recipient"}
            if result_message_id is not None:
                from pulse_system.service.native_posture import capture_result_anchor

                # Check the complete historical scope, including sources outside
                # the recent window. Never accept a foreign-page or queued input
                # as an outcome, and do not copy result text into the journal.
                self.pages._check_message(page_id, result_message_id)
                try:
                    source.update(capture_result_anchor(
                        self.pages.runtime, self._subject(page_id), context_id, result_message_id,
                        experience_id=experience_id if result_only else None,
                    ))
                except ScopeConflict as error:
                    raise PageError("invalid_experience_source", str(error), 422) from error
            if activity_outcome:
                original = record.get("source", {})
                if (not local or not record["active"] or not result_only
                        or verdict == "withdrawn" or not result_message_id
                        or record.get("representation") != "example"
                        or original.get("capture_kind") != "operator_selected_example"
                        or original.get("source_message_id") != result_message_id
                        or original.get("execution_regime") != "ordinary"
                        or source.get("result_execution_regime") != "ordinary"
                        or not source.get("result_activity_source")
                        or source["result_activity_source"] != original.get("situation_source")):
                    raise PageError("invalid_experience_source",
                        "Rate the original completed activity in its own saved result.", 422)
                source["activity_outcome"] = True
            try:
                updated = memory.record_feedback(
                    experience_id, expected_revision=revision, verdict=verdict, evidence=evidence,
                    source=source, result_only=result_only,
                )
            except (ValueError, RedactionRequired) as error:
                raise self._invalid(error) from error
            # Never return source-only encounter or private feedback to a
            # receiving Work, including after a harmful rating pauses sharing.
            return {"experience": self._public(updated, context_id, page_id)}
