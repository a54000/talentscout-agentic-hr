import type { Status } from "./api";

const LABEL: Record<Status, string> = { draft: "Draft", analysed: "Analysed", needs_human: "Needs review" };

export function StatusBadge({ status }: { status: Status }) {
  return <span className="badge" data-status={status}>{LABEL[status]}</span>;
}
