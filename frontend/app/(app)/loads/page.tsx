"use client";
import { LoadsTable } from "@/components/LoadsTable";
import { PageHeader } from "@/components/ui";

export default function AllLoads() {
  return (
    <>
      <PageHeader title="All Loads" subtitle="Every load extracted from incoming emails, with its current processing and posting status." />
      <LoadsTable />
    </>
  );
}
