"use client";
import { LoadsTable } from "@/components/LoadsTable";
import { PageHeader } from "@/components/ui";

export default function Failed() {
  return (
    <>
      <PageHeader title="Posting Failed" subtitle="Loads that Truckstop rejected or that could not be posted, including those waiting for an automatic retry." />
      <LoadsTable presetStatuses={["POSTING_FAILED", "RETRY_PENDING"]} emptyTitle="No posting failures" emptyMessage="Everything that was posted went through." />
    </>
  );
}
