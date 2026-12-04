import { STATUS_LABELS } from "@/lib/format";
import type { MeetingStatus } from "@/lib/types";

export function StatusBadge({ status }: { status: MeetingStatus }) {
  return <span className={`badge badge-${status}`}>{STATUS_LABELS[status]}</span>;
}
