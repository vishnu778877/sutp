"use client";
import { LoadsTable } from "@/components/LoadsTable";
import { PageHeader } from "@/components/ui";

export default function Processing() {
  return (
    <>
      <PageHeader title="Processing" subtitle="Loads currently moving through extraction, validation and posting. This list refreshes automatically." />
      <LoadsTable refreshMs={10000}
        presetStatuses={["EMAIL_RECEIVED", "PROCESSING", "EXTRACTION_COMPLETED", "VALIDATION_IN_PROGRESS", "READY_TO_POST", "POSTING_IN_PROGRESS"]}
        emptyTitle="Nothing in progress" emptyMessage="All received emails have been processed." />
    </>
  );
}
