/**
 * Triage state as a badge, and the control that changes it.
 *
 * The colour assignment is not decorative. `escalated` is the only state that
 * should pull an eye across the room, so it gets the hot colour; the two closed
 * states are deliberately muted because a queue full of bright "done" markers
 * makes the open work harder to see, which is the opposite of what a queue is
 * for.
 */
import { useState } from "react";
import type { CaseState } from "../lib/api";

export const STATES: CaseState[] = [
  "new",
  "triaging",
  "escalated",
  "confirmed",
  "false_positive",
];

export const STATE_LABELS: Record<CaseState, string> = {
  new: "New",
  triaging: "Triaging",
  escalated: "Escalated",
  confirmed: "Confirmed",
  false_positive: "False positive",
};

const STATE_CLASSES: Record<CaseState, string> = {
  new: "border-ink-500 bg-ink-700 text-fg-muted",
  triaging: "border-accent/40 bg-accent/10 text-accent",
  escalated: "border-hot/50 bg-hot/15 text-hot",
  confirmed: "border-warn/45 bg-warn/12 text-warn",
  false_positive: "border-ink-600 bg-ink-800 text-fg-dim",
};

/** The two states that record an analyst verdict and close the case. */
export const CLOSED: CaseState[] = ["confirmed", "false_positive"];

export function StateBadge({ state }: { state: CaseState }) {
  return (
    <span
      className={`inline-block whitespace-nowrap rounded border px-2 py-0.5 text-[11.5px] ${
        STATE_CLASSES[state] ?? STATE_CLASSES.new
      }`}
    >
      {STATE_LABELS[state] ?? state}
    </span>
  );
}

export function PriorityDot({ priority }: { priority: string | null }) {
  if (!priority) return <span className="text-fg-dim">—</span>;
  const tone =
    priority === "urgent"
      ? "bg-hot"
      : priority === "high"
        ? "bg-warn"
        : priority === "normal"
          ? "bg-accent"
          : "bg-ink-500";
  return (
    <span className="inline-flex items-center gap-1.5 text-[12px] text-fg-muted">
      <span className={`h-1.5 w-1.5 rounded-full ${tone}`} />
      {priority}
    </span>
  );
}

/**
 * State control. Closing a case is separated visually from moving it along,
 * because closing also writes a training label — an action worth a moment's
 * pause rather than one click among five identical ones.
 */
export function StatePicker({
  current,
  busy,
  onPick,
}: {
  current: CaseState;
  busy?: boolean;
  onPick: (next: CaseState) => void;
}) {
  const open: CaseState[] = ["new", "triaging", "escalated"];
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {open.map((s) => (
        <button
          key={s}
          disabled={busy || s === current}
          onClick={() => onPick(s)}
          className={`rounded border px-2.5 py-1 text-[12px] transition-colors disabled:opacity-40 ${
            s === current
              ? STATE_CLASSES[s]
              : "border-ink-600 text-fg-muted hover:border-ink-500 hover:text-fg"
          }`}
        >
          {STATE_LABELS[s]}
        </button>
      ))}

      <span className="mx-1 h-4 w-px bg-ink-600" />

      {CLOSED.map((s) => (
        <button
          key={s}
          disabled={busy || s === current}
          onClick={() => onPick(s)}
          title="Also records an analyst label for retraining"
          className={`rounded border px-2.5 py-1 text-[12px] transition-colors disabled:opacity-40 ${
            s === current
              ? STATE_CLASSES[s]
              : "border-ink-600 text-fg-muted hover:border-ink-500 hover:text-fg"
          }`}
        >
          {STATE_LABELS[s]}
        </button>
      ))}
    </div>
  );
}

/** Small inline form used for notes and watchlist entries. */
export function InlineInput({
  placeholder,
  onSubmit,
  busy,
  cta = "Add",
  width = "w-full",
}: {
  placeholder: string;
  onSubmit: (value: string) => void;
  busy?: boolean;
  cta?: string;
  width?: string;
}) {
  const [value, setValue] = useState("");
  const submit = () => {
    if (!value.trim()) return;
    onSubmit(value.trim());
    setValue("");
  };
  return (
    <div className={`flex gap-2 ${width}`}>
      <input
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => e.key === "Enter" && submit()}
        placeholder={placeholder}
        spellCheck={false}
        className="min-w-0 flex-1 rounded border border-ink-600 bg-ink-900 px-2.5 py-1.5 text-[12.5px] text-fg placeholder:text-fg-dim focus:border-accent focus:outline-none"
      />
      <button
        onClick={submit}
        disabled={busy || !value.trim()}
        className="shrink-0 rounded border border-ink-600 px-3 py-1.5 text-[12.5px] text-fg-muted transition-colors hover:border-accent hover:text-accent disabled:opacity-40"
      >
        {cta}
      </button>
    </div>
  );
}
