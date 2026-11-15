"""Frame-confirmed combat continuity; a missing or empty bar never proves victory."""

from dataclasses import dataclass


@dataclass
class EncounterState:
    transition_timeout: float = 45
    state: str = "engaging"
    missing_since: float | None = None
    visible_since: float | None = None
    visible_frames: int = 0
    last_frame: float | None = None
    resumptions: int = 0
    candidate: str | None = None
    candidate_since: float | None = None
    candidate_frame: float | None = None
    candidate_frames: int = 0
    evidence: str | None = None

    def observe(self, visible, frame_id, now):
        if self.state == "cleared":
            return False
        if frame_id == self.last_frame:
            return visible and self.state == "active"
        self.last_frame = frame_id
        if visible:
            self.clear_candidate()
            self.visible_since = now if self.visible_since is None else self.visible_since
            self.visible_frames += 1
            if self.visible_frames >= 2 and now - self.visible_since >= 0.08:
                if self.missing_since is not None:
                    self.resumptions += 1
                self.state = "active"
                self.missing_since = None
            return self.state == "active"
        self.visible_frames, self.visible_since = 0, None
        self.missing_since = now if self.missing_since is None else self.missing_since
        if self.state not in {"cleared", "settlement"}:
            self.state = "transition"
        return False

    def clear_candidate(self):
        self.candidate = self.candidate_since = self.candidate_frame = None
        self.candidate_frames = 0

    def confirm_end(self, signal, frame_id, now):
        """Require the same independent end signal on separated fresh frames."""
        if self.missing_since is None or self.visible_frames or not signal:
            self.clear_candidate()
            if self.state == "settlement":
                self.state = "transition"
            return False
        if signal != self.candidate:
            self.candidate, self.candidate_since = signal, now
            self.candidate_frame, self.candidate_frames = frame_id, 1
            self.state = "settlement"
            return False
        if frame_id == self.candidate_frame:
            return False
        self.candidate_frame = frame_id
        self.candidate_frames += 1
        if now - self.candidate_since >= 0.4 and now - self.missing_since >= 1:
            self.state, self.evidence = "cleared", signal
            return True
        return False

    def timed_out(self, now):
        return (
            self.missing_since is not None and now - self.missing_since >= self.transition_timeout
        )

    def report(self):
        return {
            "state": self.state,
            "resumptions": self.resumptions,
            "end_evidence": self.evidence,
            "reward_verified": False,
        }
