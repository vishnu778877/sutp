export type Role = "owner" | "admin" | "member" | "viewer";
export interface User { id: string; email: string; full_name: string; role: Role; series?: number | null }
export interface Org { id: string; name: string }
export interface AuthResponse { access_token: string; token_type: string; user: User; organization: Org }
export interface Impersonator { email: string; full_name: string }
export interface Me { user: User; organization: Org; impersonator?: Impersonator | null }
export interface UserRow extends User {
  created_at: string; series: number | null; auto_post: boolean; active: boolean; last_sign_in: string | null;
  mailbox: { email: string; status: string } | null;
}
export interface LoadOwner { id: string; name: string; series: number | null }

export type LoadStatus =
  | "EMAIL_RECEIVED" | "PROCESSING" | "EXTRACTION_COMPLETED" | "VALIDATION_IN_PROGRESS"
  | "NEEDS_HUMAN_REVIEW" | "READY_TO_POST" | "POSTING_IN_PROGRESS" | "POSTED_SUCCESSFULLY"
  | "POSTING_FAILED" | "RETRY_PENDING" | "DUPLICATE_DETECTED" | "IGNORED";

export interface LoadListItem {
  id: string; internal_load_id: string; email_subject: string | null; sender: string | null;
  origin: string | null; destination: string | null; pickup_date: string | null; equipment: string | null;
  weight: string | number | null; rate: string | number | null;
  extraction_status: "PENDING" | "COMPLETED" | "FAILED"; status: LoadStatus;
  truckstop_load_id: string | null; received_at: string; issue_count: number;
  customer_rate: number | null; posted_rate: number | null; customer_reference: string | null; truckstop_number: string | null;
  owner?: string | null;
  archived?: boolean;
}
export interface LoadsPage { items: LoadListItem[]; total: number; page: number; page_size: number }

export interface ActivityLog {
  id: string; created_at: string; actor: string | null; action: string; entity_type: string | null;
  entity_id: string | null; message: string; metadata?: Record<string, unknown> | null;
}

export interface DashboardSummary {
  kpis: {
    total_emails_received: number; emails_processed: number; loads_extracted: number;
    successfully_posted: number; needs_human_review: number; posting_failed: number;
    duplicate_loads: number; currently_processing: number;
  };
  posting_success_rate: number | null;
  exception_rate: number | null;
  overview: { date: string; extracted: number; posted: number; review: number; failed: number }[];
  recent_posted: LoadListItem[]; recent_review: LoadListItem[]; recent_failed: LoadListItem[];
  gmail: { status: string; account_email: string | null; last_sync_at: string | null };
  truckstop: { status: string; environment: string | null; health: string | null };
  recent_activity: ActivityLog[];
}

export interface FieldSchemaItem {
  key: string; label: string; group: "General" | "Pickup" | "Delivery" | "Rate";
  type: "text" | "number" | "date" | "time" | "textarea"; required_for_truckstop: boolean;
}
export interface Candidate { value: string | number | null; source: string | null; confidence: number | null; evidence: string | null }
export interface FieldMeta {
  confidence: number | null; source: string | null; evidence: string | null; conflict: boolean; candidates: Candidate[];
}
export interface Issue {
  code: string;
  kind: "missing" | "invalid" | "conflict" | "low_confidence" | "unmapped" | "duplicate" | "business" | "extraction" | "ai_review";
  severity: "error" | "warning"; field: string | null; message: string;
  suggested_value?: string | number | null; evidence?: string;
}
export interface Attachment { id: string; filename: string; mime_type: string; size_bytes: number; extraction_status: string }
export interface PostingAttempt {
  id: string; attempt_no: number; status: string; http_status: number | null; error_message: string | null;
  started_at: string; finished_at: string | null; retry_at: string | null;
}
export type LoadAction = "edit" | "revalidate" | "retry_post" | "confirm_not_duplicate" | "ignore" | "delete_from_truckstop" | "update_on_truckstop" | "refresh" | "boost";
export interface LoadDetail {
  load: LoadListItem;
  mailbox?: { email: string | null; owner: string | null } | null;
  fields: Record<string, string | number | null>;
  field_meta: Record<string, FieldMeta>;
  issues: Issue[];
  email: {
    id: string; gmail_message_id: string; gmail_thread_id: string; sender: string; subject: string;
    received_at: string; body_text: string | null; classification: string | null; attachments: Attachment[];
  } | null;
  posting_attempts: PostingAttempt[];
  truckstop: {
    truckstop_load_id: string | null; state: string | null; payload: Record<string, unknown> | null;
    response: Record<string, unknown> | null; posted_at: string | null; environment: string | null;
  };
  activity: ActivityLog[];
  allowed_actions: LoadAction[];
}

export interface GmailConfig {
  sync_frequency_seconds: number; labels: string[]; sender_filters: string[]; subject_filters: string[];
  processing_start_date: string | null;
}
export interface GmailStatus {
  connected: boolean; status: "DISCONNECTED" | "CONNECTED" | "ERROR" | "REVOKED";
  account_email: string | null; auth_type: "oauth" | "imap" | null; oauth_configured: boolean; last_sync_at: string | null; last_error: string | null; config: GmailConfig;
}
export interface TruckstopStatus {
  configured: boolean; environment: "integration" | "production" | "mock";
  auth_status: "OK" | "FAILED" | "UNCONFIGURED" | "UNKNOWN";
  health: "healthy" | "degraded" | "down" | "unconfigured";
  last_success_at: string | null; last_failure_at: string | null; post_as_user_id: string | null;
  client_id_masked: string | null; username: string | null;
  token?: { has_access_token: boolean; access_token_expires_at: string | null; has_refresh_token: boolean };
}
export interface TruckstopError {
  id: string; created_at: string; operation: string; http_status: number | null; error_message: string; load_id: string | null;
}
export interface TruckstopReference {
  equipment_types: { id: number | string; code: string; description: string }[];
  commodities: { id: number | string; name: string }[];
  equipment_options: { id: number | string; code: string; definition: string }[];
}

export interface LlmProviderInfo { key: "openai" | "anthropic" | "gemini" | "openai_compatible"; label: string; needs_base_url: boolean }
export interface LlmConfig {
  id: string; label: string; provider: LlmProviderInfo["key"]; model: string; base_url: string | null;
  api_key_masked: string; is_active: boolean; is_fallback: boolean; created_at: string;
}

export interface Rules {
  gmail_monitoring_enabled: boolean; auto_extraction_enabled: boolean; auto_posting_enabled: boolean;
  ai_review_enabled?: boolean;
  sender_filters: string[]; subject_filters: string[]; label_filters: string[];
  processing_start_date: string | null; trusted_senders: string[]; required_fields: string[];
  min_confidence: number;
  duplicate_detection: { enabled: boolean; strict_match_fields: string[] };
  max_post_retries: number;
  notify_in_app: { posted: boolean; review: boolean; failed: boolean; integration: boolean; duplicate: boolean };
  notify_email: { enabled: boolean; recipients: string[] };
  daily_clear?: { enabled: boolean; time: string; timezone: string; include_manual?: boolean };
  daily_clear_last_cutoff?: string | null;
}

export interface NotificationItem {
  id: string; created_at: string; kind: string; title: string; message: string; load_id: string | null; read: boolean;
}

export interface OAuthConfig {
  configured: boolean; source: "ui" | "env" | null; client_id: string | null; client_secret_masked: string | null;
  redirect_uri: string; suggested_redirect_uri: string; custom_redirect_uri: boolean; reconnect_required?: boolean;
}

// ---- Posting Policy module (backend/app/policy): an ordered list of rules, run top to bottom
export interface PolicyCondition { field: string; op: string; value?: string | number | string[] | null }
export interface PolicyAction {
  type: "rate" | "rate_round" | "fill" | "public" | "note" | "review" | "warning" | "block";
  op?: string | null; value?: number | string | null; mode?: string | null; to?: number | null;
  field?: string | null; item?: string | null; show?: boolean | null; text?: string | null;
}
export interface PolicyRule {
  id: string; name: string; enabled: boolean; customer_ids: string[]; conditions: PolicyCondition[];
  ai_condition: string | null; actions: PolicyAction[]; stop: boolean; summary?: string;
}
export interface PostingPolicy { enabled: boolean; rules: PolicyRule[] }
export interface PolicyCatalog {
  condition_fields: Record<string, string>; ops: Record<string, string>; no_value_ops: string[];
  action_types: Record<string, string>; rate_ops: Record<string, string>; round_modes: Record<string, string>;
  public_items: Record<string, string>; date_tokens: Record<string, string>; fill_fields: Record<string, string>;
}
export interface RuleBuild { rule: PolicyRule; summary: string; explanation: string; ambiguities: string[] }
export interface RuleTestRow {
  load_id: string; internal_load_id: string; matches: boolean; rate_before: number | null; rate_after: number | null;
  changes_after: string[]; controls: string[]; would_fill: { field: string; value: unknown; rule: string }[];
  ai?: { checked: boolean; is_true?: boolean; explanation: string };
}
export interface RuleTest { summary: string; results: RuleTestRow[] }
export interface CustomerProfile {
  id: string; name: string; is_active: boolean;
  sender_emails: string[]; email_domains: string[]; aliases: string[];
  default_equipment_type: string | null; default_equipment_requirements: string | null; default_commodity: string | null;
  default_weight_lbs: number | null; same_day_pickup: boolean; pickup_cutoff: string | null;
  operational_instructions: string | null; carrier_notes: string | null;
  margin_pct: number | null; post_without_rate: boolean;
  updated_by: string | null; updated_at: string | null; created_at: string | null; load_count?: number; rules?: string[];
}
export interface LoadPolicyView {
  enabled: boolean;
  customer: { id: string; name: string; operational_instructions: string | null } | null;
  filled_by_policy: { field: string; value: unknown; source: string; why: string | null }[];
  matched: { id: string; name: string }[];
  would_fill: { field: string; value: unknown; rule: string }[];
  customer_rate: number | null; carrier_rate: number | null; rate_steps: string[];
  changes: string[]; controls: Issue[]; ai_rules: { id: string; name: string; ai_condition: string }[];
  internal_payload: Record<string, unknown> | null; public_payload: Record<string, unknown> | null;
}export interface ProcessingState {
  paused: boolean; paused_at: string | null; paused_by: string | null; resume_from: string | null; waiting_emails: number;
  ai_outage?: { kind: string; since: string; detail?: string } | null;
}
