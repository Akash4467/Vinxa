import Link from "next/link";

import { StatusBadge } from "@/components/StatusBadge";
import { dateTime, duration } from "@/lib/format";
import type { MeetingListItem } from "@/lib/types";

export function MeetingList({ meetings, empty }: { meetings: MeetingListItem[]; empty: string }) {
  if (!meetings.length) return <p className="muted">{empty}</p>;
  return (
    <ul className="meeting-list">
      {meetings.map((meeting) => (
        <li key={meeting.id}>
          <Link href={meetingHref(meeting)} className="meeting-row">
            <span className="meeting-title">{meeting.title}</span>
            <span className="muted">{dateTime(meeting.created_at)}</span>
            <span className="muted tabular">{duration(meeting.duration_ms)}</span>
            <span className="meeting-flags">
              {meeting.has_summary && <span className="chip">Notes</span>}
              <StatusBadge status={meeting.status} />
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

/** A meeting still being recorded opens the recorder; any other opens its details. */
export function meetingHref(meeting: { id: string; status: string }): string {
  const page = meeting.status === "recording" || meeting.status === "created" ? "record" : "meeting";
  return `/${page}/?id=${meeting.id}`;
}
