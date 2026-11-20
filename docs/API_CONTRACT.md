# API contract (backend FastAPI, all JSON, prefix /api)

Auth: `Authorization: Bearer <jwt>` on everything except /auth/login, /auth/register, /gmail/oauth/callback.
Errors: HTTP 4xx/5xx with `{"detail": "message"}` (422 validation: detail is a list of {loc,msg}).
Timestamps: ISO-8601 UTC strings. IDs: UUID strings. Roles: owner|admin|member|viewer (viewer read-only; integrations/rules/users need admin|owner).

## Auth
- POST /auth/register {email,password,full_name,organization_name} -> AuthResponse
- POST /auth/login {email,password} -> AuthResponse
  AuthResponse = {access_token, token_type:"bearer", user:{id,email,full_name,role}, organization:{id,name}}
- POST /auth/logout -> {ok:true}
- GET /auth/me -> {user, organization}
- GET /users -> [{id,email,full_name,role,created_at}] ; POST /users {email,full_name,password,role} ; DELETE /users/{id}

## Dashboard
GET /dashboard/summary -> {
 kpis:{total_emails_received,emails_processed,loads_extracted,successfully_posted,needs_human_review,posting_failed,duplicate_loads,currently_processing},
 posting_success_rate (0-1 or null), exception_rate (0-1 or null),
 overview:[{date:"YYYY-MM-DD",extracted,posted,review,failed}]  (last 14 days),
 recent_posted:[LoadListItem], recent_review:[LoadListItem], recent_failed:[LoadListItem],
 gmail:{status,account_email,last_sync_at}, truckstop:{status,environment,health},
 recent_activity:[ActivityLog] }

## Loads
LoadListItem = {id, internal_load_id, email_subject, sender, origin, destination, pickup_date, equipment, weight, rate,
  extraction_status ("PENDING"|"COMPLETED"|"FAILED"), status (state-machine status), truckstop_load_id|null, received_at, issue_count}
Statuses: EMAIL_RECEIVED PROCESSING EXTRACTION_COMPLETED VALIDATION_IN_PROGRESS NEEDS_HUMAN_REVIEW READY_TO_POST POSTING_IN_PROGRESS POSTED_SUCCESSFULLY POSTING_FAILED RETRY_PENDING DUPLICATE_DETECTED IGNORED

- GET /loads?statuses=A,B&q=&sort=received_at|pickup_date|status|internal_load_id&order=asc|desc&page=1&page_size=25&date_from=YYYY-MM-DD&date_to=&equipment=&origin=&destination=
  -> {items:[LoadListItem], total, page, page_size}
- GET /loads/field-schema -> [{key,label,group("General"|"Pickup"|"Delivery"|"Rate"),type("text"|"number"|"date"|"time"|"textarea"),required_for_truckstop:boolean}]
- GET /loads/filters -> {equipment:[string]}
- GET /loads/{id} -> LoadDetail = {
   load: LoadListItem,
   fields: {<field_key>: string|number|null},
   field_meta: {<field_key>: {confidence:0-1|null, source:string|null, evidence:string|null, conflict:boolean, candidates:[{value,source,confidence,evidence}]}},
   issues:[{code,kind("missing"|"invalid"|"conflict"|"low_confidence"|"unmapped"|"duplicate"|"business"|"extraction"),severity("error"|"warning"),field|null,message}],
   email:{id,gmail_message_id,gmail_thread_id,sender,subject,received_at,body_text,classification,attachments:[{id,filename,mime_type,size_bytes,extraction_status}]},
   posting_attempts:[{id,attempt_no,status,http_status,error_message,started_at,finished_at,retry_at}],
   truckstop:{truckstop_load_id|null,state|null,payload:object|null,response:object|null,posted_at|null},
   activity:[ActivityLog], allowed_actions:[ "edit"|"revalidate"|"retry_post"|"ignore"|"delete_from_truckstop"|"refresh"|"boost" ] }
- PATCH /loads/{id}/fields {fields:{<field_key>:value|null}} -> LoadDetail  (saves, revalidates, auto-posts if valid; no approval step)
- POST /loads/{id}/revalidate -> LoadDetail ; POST /loads/{id}/retry-post -> LoadDetail ; POST /loads/{id}/ignore -> LoadDetail
- POST /loads/{id}/truckstop/delete {reason,comment} ; POST /loads/{id}/truckstop/refresh ; POST /loads/{id}/truckstop/boost -> LoadDetail
- GET /attachments/{id}/download -> file bytes

Field keys (flat): customer_load_reference commodity equipment_type equipment_requirements weight truck_quantity length width height pallet_count piece_count special_instructions load_notes
 pickup_company pickup_address pickup_city pickup_state pickup_zip pickup_country pickup_date pickup_early_time pickup_late_time pickup_contact_name pickup_contact_phone pickup_reference
 delivery_company delivery_address delivery_city delivery_state delivery_zip delivery_country delivery_date delivery_early_time delivery_late_time delivery_contact_name delivery_contact_phone delivery_reference
 rate currency rate_type all_in_rate rate_notes
(always use /loads/field-schema to render forms.)

## Gmail
- GET /gmail/status -> {connected:boolean,status:"DISCONNECTED"|"CONNECTED"|"ERROR"|"REVOKED",account_email|null,last_sync_at|null,last_error|null,
    config:{sync_frequency_seconds:number,labels:[string],sender_filters:[string],subject_filters:[string],processing_start_date:"YYYY-MM-DD"|null}}
- POST /gmail/connect -> {authorization_url}   (frontend does window.location = url; callback redirects browser to /email-integration?connected=1 or ?error=msg)
- POST /gmail/disconnect ; POST /gmail/sync-now ; PUT /gmail/config (config object) ; GET /gmail/labels -> [{id,name}]

## Truckstop
- GET /truckstop/status -> {configured,environment:"integration"|"production"|"mock",auth_status:"OK"|"FAILED"|"UNCONFIGURED"|"UNKNOWN",health:"healthy"|"degraded"|"down"|"unconfigured",last_success_at,last_failure_at,post_as_user_id|null,client_id_masked|null,username|null}
- PUT /truckstop/credentials {environment,client_id,client_secret,username,password,post_as_user_id?} (secrets write-only)
- POST /truckstop/test -> {ok,message}
- GET /truckstop/errors?page= -> {items:[{id,created_at,operation,http_status,error_message,load_id|null}],total}
- GET /truckstop/mapping -> object ; PUT /truckstop/mapping object  (reference-value mapping config)
- GET /truckstop/reference -> {equipment_types:[{id,code,description}],commodities:[{id,name}],equipment_options:[{id,code,definition}]}

## LLM providers (user-supplied keys; no default provider)
- GET /llm/providers -> [{key:"openai"|"anthropic"|"gemini"|"openai_compatible",label,needs_base_url:boolean}]
- GET /llm/configs -> [{id,label,provider,model,base_url|null,api_key_masked,is_active,created_at}]
- POST /llm/configs {label,provider,model,api_key,base_url?} ; PUT /llm/configs/{id} (api_key optional) ; DELETE /llm/configs/{id}
- POST /llm/configs/{id}/activate ; POST /llm/configs/{id}/test -> {ok,message}

## Automation rules
GET/PUT /rules -> {gmail_monitoring_enabled,auto_extraction_enabled,auto_posting_enabled,sender_filters:[string],subject_filters:[string],label_filters:[string],processing_start_date,trusted_senders:[string],
  required_fields:[field_key],min_confidence:number(0-1),duplicate_detection:{enabled,strict_match_fields:[string]},max_post_retries:number,
  notify_in_app:{posted,review,failed,integration,duplicate}:booleans, notify_email:{enabled,recipients:[string]}}

## Activity & notifications
- GET /activity?page=&page_size=&entity_type=&q= -> {items:[ActivityLog],total}
  ActivityLog={id,created_at,actor,action,entity_type,entity_id,message,metadata}
- GET /notifications?unread=true -> {items:[{id,created_at,kind,title,message,load_id|null,read}],unread_count}
- POST /notifications/{id}/read ; POST /notifications/read-all
