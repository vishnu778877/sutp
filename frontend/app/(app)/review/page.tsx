"use client";
import { LoadsTable } from "@/components/LoadsTable";
import { ErrorBanner, PageHeader } from "@/components/ui";

export default function Review() {
  return (
    <>
      <PageHeader title="Needs Human Review" subtitle="Exception queue" />
      <ErrorBanner tone="info" message="This is an exception queue, not an approval queue. Valid loads post automatically. Loads land here only when information is missing, invalid, conflicting or low-confidence. Fix the flagged fields and the load is revalidated and posted automatically." />
      <LoadsTable presetStatuses={["NEEDS_HUMAN_REVIEW"]} emptyTitle="No exceptions" emptyMessage="Nothing needs attention right now." />
    </>
  );
}
