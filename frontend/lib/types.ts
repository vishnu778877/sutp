export type Role = "owner" | "admin" | "member" | "viewer";
export interface User { id: string; email: string; full_name: string; role: Role }
export interface Org { id: string; name: string }
export interface AuthResponse { access_token: string; token_type: string; user: User; organization: Org }
export interface Me { user: User; organization: Org }
export interface UserRow extends User { created_at: string }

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
    response: Record<string, unknown> | null; posted_at: string | null;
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
}

export interface NotificationItem {
  id: string; created_at: string; kind: string; title: string; message: string; load_id: string | null; read: boolean;
}

export interface OAuthConfig {
  configured: boolean; source: "ui" | "env" | null; client_id: string | null; client_secret_masked: string | null;
  redirect_uri: string; suggested_redirect_uri: string; custom_redirect_uri: boolean; reconnect_required?: boolean;
}
