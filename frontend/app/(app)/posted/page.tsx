"use client";
import { LoadsTable } from "@/components/LoadsTable";
import { PageHeader } from "@/components/ui";

export default function Posted() {
  return (
    <>
      <PageHeader title="Successfully Posted" subtitle="Loads that were validated and automatically posted to Truckstop." />
      <LoadsTable presetStatuses={["POSTED_SUCCESSFULLY"]} emptyTitle="No posted loads yet" emptyMessage="Valid loads are posted automatically and will appear here." />
    </>
  );
}
