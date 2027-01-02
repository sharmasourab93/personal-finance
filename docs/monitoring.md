# Monitoring

Alarms and a dashboard for the Email Reader, BookKeeper, the ledger and the NAT switch, all on `dev`. They are in
[monitoring.yml](../infra/cfn/monitoring.yml). They send no messages yet, so look at the dashboard
`personal-finance-dev` in CloudWatch.

## How a failure becomes an alarm

1. The code writes one log line: `{"event": "failure", "reason": "unsupported_statement", "item": "june.pdf", "attempt": 3}`.
2. SQS gives a message three attempts: about every two minutes in the Email Reader, and every two and a half minutes in
   BookKeeper. Then it moves to the dead-letter queue.
3. CloudWatch searches the logs every five minutes and takes the highest attempt of each item. **At three, the alarm turns
   red.** It shows a line for each item, with its reason.

The ledger and the NAT switch have no queue, so their first failure counts. The alarm of the ledger shows the stage, the reason
and the run.

An alarm stays red for about an hour after the last failure (`AlarmPeriodSeconds`). The dashboard shows 14 days.

## Finding the email, the file or the run

- **Email Reader.** Look up the item as `message_id` in the DynamoDB table of the emails.
- **BookKeeper.** The item is the name of the file in S3.
- **Ledger.** The number is the `run_id` in `ledger.runs`. A check saves nothing, so its number is not in the table.
- **NAT switch.** The item is `nat on`, `nat off` or `nat confirm off`.

To narrow down the dashboard, type a part of a Lambda name, a reason or a file name in the search box at the top. A dot
shows everything.

## The alarms

All names start with `personal-finance-dev-`.

| Alarm | Meaning | What to do |
|---|---|---|
| `email-reader-failures`, `book-keeper-failures`, `ledger-failures` | An email or a document failed its third attempt, or a stage of the ledger failed | Read the reason and the item |
| `ledger-stopped` | A ledger run ended with an error. If the failure alarm is quiet, it crashed, timed out, ran out of memory or could not start | See **Crashes and timeouts** |
| `nat-switch-failures` | The NAT instance was not created, or not deleted | Read the reason. If **Last finished work** shows a later success, the second start corrected it. |
| `nat-switch-stopped` | The NAT switch ended with an error. If the failure alarm is quiet, it crashed, timed out or could not start | See **Crashes and timeouts** |
| `email-reader-dlq` | A discovery request or a new email failed on every attempt | Correct the cause, then send the event again |
| `email-reader-extraction-dlq` | An email failed on all three attempts, or the Lambda crashed each time | Correct the cause, then redrive the queue |
| `sqs-attachment-ingestion-dlq` | A document failed on all three attempts in BookKeeper, or the Lambda crashed each time | Correct the cause, then redrive the queue |
| `email-reader-extraction-stuck`, `sqs-attachment-ingestion-stuck` | Messages have waited for more than six hours | Check that the Lambda and its trigger are on |
| `schedule-lost` | A schedule gave up, so its work did not start | Start the event by hand |

The queue alarms stay red until the queue is empty.

## Deploying

1. Run **Deploy Personal Finance SQS** for `sqs-attachment-ingestion.json`.
2. Deploy all Lambdas.
3. Run **Deploy Personal Finance Monitoring** with the preview option off. The settings are in
   [monitoring.json](../infra/params/monitoring.json).

**To test it,** invoke the ledger Lambda with `{"action": "test"}`. It refuses the event, saves nothing, and the alarm
`ledger-failures` shows `start` and `invalid_event` within about five minutes.

## Good to know

- **A crash or a timeout** writes no failure line. It shows in the dead-letter alarm and in the tables of the dashboard.
- **Discovery** is tried again by AWS. `email-reader-dlq` turns red after the last attempt.
- **Monthly work:** compare **Last finished work** on the dashboard with the schedule.

## All reasons

### Email Reader

| Reason | Meaning |
|---|---|
| `ambiguous_notification_event` | The alert fits more than one template. The templates must be made stricter. |
| `attachment_not_found` | Gmail no longer has the attachment. |
| `configured_label_not_found` | Gmail does not have the label. It was renamed or deleted. |
| `conflicting_attachment_filters` | The search asks for emails with and without attachments. This is a mistake in the code. |
| `conflicting_notification_labels` | Two alert labels match the same email. Correct the labels in Gmail. |
| `credentials_loader_failed`, `credentials_not_configured`, `env_requires_external_resolution`, `gmail_access_denied`, `gmail_unauthorized`, `incomplete_credentials_environment`, `invalid_authentication_configuration`, `invalid_credentials_configuration`, `invalid_credentials_environment`, `missing_oauth_credentials_or_refresh_token`, `mixed_credentials_environment`, `oauth_access_denied`, `oauth_invalid_client`, `oauth_invalid_grant`, `oauth_invalid_request`, `oauth_invalid_scope`, `oauth_unauthorized_client` | Gmail cannot be reached with the current settings. Authorize Gmail again and deploy them. |
| `discovery_failed` | At least one label could not be scanned. |
| `discovery_not_configured`, `duplicate_email_provider`, `dynamodb_client_not_configured`, `extraction_not_configured`, `extraction_queue_initialization_failed`, `extraction_queue_not_configured`, `invalid_discovery_configuration`, `invalid_extraction_configuration`, `invalid_secret_configuration`, `invalid_secret_reference`, `invalid_ssm_path`, `persistence_not_configured`, `provider_routing_not_configured`, `s3_configuration_missing`, `ssm_reference_not_configured`, `transaction_stream_not_configured` | The Lambda has a missing or wrong setting. Deploy the Email Reader again. |
| `dynamodb_access_denied` | DynamoDB denied access. Check the role of the Lambda. |
| `dynamodb_condition_failed` | The row was changed by another run. The next attempt reads it again. |
| `dynamodb_conflict` | Two writes met at the same moment. The next attempt can work. |
| `dynamodb_credentials_unavailable` | The Lambda could not reach DynamoDB. |
| `dynamodb_initialization_failed` | The DynamoDB client could not be created. Check the settings and the layer. |
| `dynamodb_invalid_pagination`, `dynamodb_invalid_response` | DynamoDB gave an answer that the code does not expect. |
| `dynamodb_invalid_request`, `dynamodb_serialization_failed` | The code sent DynamoDB a request that is not valid. This is a mistake in the code. |
| `dynamodb_invalid_timestamp` | A saved date is not valid. |
| `dynamodb_request_failed` | A DynamoDB request failed. See the cause. |
| `dynamodb_resource_not_found` | The DynamoDB table does not exist. Check the table names. |
| `dynamodb_temporarily_unavailable` | DynamoDB was not available for a moment. The next attempt can work. |
| `dynamodb_throttled` | Too many DynamoDB requests. The next attempt can work. |
| `dynamodb_transport_failed` | DynamoDB could not be reached. Check the NAT instance or the endpoint. |
| `empty_pdf` | The PDF has no pages. |
| `encrypted_pdf_rejected` | The PDF is still protected. |
| `extraction_task_enqueue_failed` | A new email could not be sent to the extraction queue. Lambda tries again. |
| `gmail_access_denied_or_rate_limited` | Gmail refused the request: no access, or too many requests. |
| `gmail_client_initialization_failed`, `gmail_dependencies_unavailable` | The Gmail client could not be created. Check the settings and the dependency layer. |
| `gmail_rate_limited` | Too many Gmail requests in a minute. The next attempt can work. |
| `gmail_request_failed` | A Gmail request failed. Check the NAT instance if this repeats. |
| `gmail_resource_not_found` | Gmail does not have the requested item. |
| `gmail_temporarily_unavailable` | Gmail was not available for a moment. The next attempt can work. |
| `insufficient_execution_time` | The Lambda had too little time left. The next attempt continues with the remaining emails. |
| `invalid_attachment_encoding` | The content of the attachment is damaged. |
| `invalid_attachment_filename` | The file name of the attachment is not valid. |
| `invalid_attachment_reference`, `invalid_gmail_pagination`, `invalid_gmail_response`, `invalid_message_id`, `invalid_response_context`, `invalid_response_method` | Gmail gave an answer that the code does not expect. |
| `invalid_connection` | The event is for a Gmail connection that is not configured. |
| `invalid_destination`, `invalid_destination_snapshot`, `invalid_email_metadata`, `invalid_key_component`, `invalid_metadata` | The place for the file in S3 could not be built from the email. |
| `invalid_discovery_selection` | The discovery event has a wrong or missing field. |
| `invalid_email_provider` | The email has no known mail provider. |
| `invalid_extraction_connection` | The email belongs to a Gmail connection that is not configured. |
| `invalid_extraction_status` | The saved status of the email is not known. |
| `invalid_extraction_task`, `invalid_sqs_message_id`, `invalid_stream_record`, `invalid_stream_sequence_number`, `unexpected_extraction_queue_source`, `unexpected_stream_source` | An event has a wrong format or comes from an unknown source. |
| `invalid_folder_configuration`, `invalid_password_alias`, `invalid_statement_configuration`, `overlapping_s3_prefixes` | The settings of a label are not valid. Correct them. |
| `invalid_label_configuration`, `invalid_label_priority` | A row of the label table is not valid. Correct the label. |
| `invalid_mail_export` | The result of the email could not be saved. This is a mistake in the code. |
| `invalid_message_body` | The text of the email could not be decoded. |
| `invalid_message_query` | The Gmail search is not valid. This is a mistake in the code. |
| `invalid_message_timestamp` | The email has no valid date. |
| `invalid_notification_amount`, `invalid_notification_date`, `invalid_notification_field`, `invalid_notification_time` | A field of the alert could not be read. The template needs an update. |
| `invalid_notification_registration` | The email was registered as an alert without a valid label. |
| `invalid_pdf` | The attachment is not a valid PDF. |
| `invalid_processing_type` | The saved kind of the email is not known. |
| `invalid_ssm_pagination`, `invalid_ssm_response`, `ssm_parameter_unavailable`, `ssm_parameters_unavailable` | A parameter could not be read from SSM. Check the NAT instance first, then the role. |
| `invalid_statement_s3_prefix` | The folder of a label is not valid, or two rows of the label table have different folders for it. Correct `s3_path` in the label table. |
| `investment_reservation_mismatch` | The investment email does not fit its label. |
| `label_not_configured` | The label of the event is not in the label table. Check the schedule and the label. |
| `label_not_eligible` | The label is switched off for this kind of scan. |
| `message_body_unavailable` | The email has no text that can be read. |
| `message_identity_mismatch` | Gmail returned a different email than requested. |
| `message_label_mismatch` | The email no longer has the label. |
| `message_not_found` | The email is no longer in Gmail. |
| `message_structure_too_deep` | The email has too many nested parts. |
| `missing_notification_date` | The alert has no date. The template needs an update. |
| `no_configured_label` | The email has none of the configured labels any more. |
| `oauth_refresh_failed` | The Gmail login could not be renewed. Authorize Gmail again if this repeats. |
| `oauth_service_unavailable` | The Google login service was not available. The next attempt can work. |
| `oauth_transport_failed` | Google could not be reached for the login. Check the NAT instance. |
| `pdf_decryption_failed` | The PDF could not be opened. |
| `pdf_library_unavailable` | The PDF library is missing. Deploy the Email Reader again. |
| `pdf_password_invalid`, `pdf_password_unavailable` | The PDF could not be opened. Correct the settings of its label. |
| `pdf_rewrite_failed` | The PDF could not be prepared for BookKeeper. |
| `processing_type_mismatch` | The email was registered as a statement but is an alert, or the other way round. Check its label. |
| `s3_existing_object_check_failed`, `s3_head_failed` | S3 could not say if the file exists. The next attempt can work. |
| `s3_object_conflict`, `s3_object_name_conflict` | S3 already has a file with this name and other content. A person must review it. |
| `s3_upload_failed` | The file could not be stored in S3. Check the role and the NAT instance. |
| `single_label_required` | The search needs exactly one label. This is a mistake in the code. |
| `statement_route_not_configured` | The label has no folder. Add `s3_path` to its row in the label table. |
| `stream_batch_failed` | At least one new email could not be passed on. |
| `unreadable_pdf` | The PDF is damaged and cannot be read. |
| `unrecognized_coin_layout`, `unrecognized_notification_layout`, `unrecognized_vested_layout` | The bank changed the text of this email, or it is a new kind. The template needs an update. |
| `unsupported_email_provider` | The email has a mail provider that is not supported. |
| `unsupported_notification_attachment` | An alert email has an attachment. Alerts are read from the text only. |
| `unsupported_notification_issuer` | The alert comes from a sender that is not expected for its label. |
| `unsupported_notification_label` | The label has no alert template. |
| `unsupported_notification_subject` | The subject of the alert is not known. It is a new kind, or not a transaction. |

### BookKeeper

| Reason | Meaning |
|---|---|
| `ambiguous_statement_reader` | More than one reader accepts this document. The readers must be made stricter. |
| `aurora_connection_invalid_json`, `aurora_connection_missing_fields`, `aurora_parameter_not_found`, `aurora_parameter_not_secure`, `database_not_configured` | The database settings are missing or not valid. Correct them. |
| `aurora_parameter_unavailable` | The database settings could not be read. Check the NAT instance first. |
| `aurora_probe_invalid_result` | The database gave an unexpected answer to a test query. |
| `aurora_probe_unavailable` | The database did not wake up or could not be reached in time. Check the NAT instance and Aurora. |
| `aurora_resuming` | The database was still waking up. SQS tries again. |
| `aurora_statement_failed` | The database refused a statement. The cause has the SQL state. |
| `aws_access_denied` | AWS denied access. Check the role of the Lambda. |
| `aws_credentials_expired` | The session of the Lambda expired. A new start corrects this. |
| `closing_balance_mismatch` | The transactions do not add up to the printed closing balance. Nothing was saved. |
| `document_not_found` | The document is not in S3 any more. |
| `document_read_failed` | The document could not be read from S3. SQS tries again. |
| `encrypted_pdf` | The PDF is still protected. |
| `extraction_failed` | A row or a field of the document could not be read. |
| `invalid_document_location` | The location of the document is not allowed. Check the bucket and the folder. |
| `invalid_event` | The Lambda received an event that it does not know. Nothing was processed. |
| `invalid_message` | The queue message is not a valid S3 notification. |
| `invalid_notification_payload` | The saved alert has a missing or wrong field. |
| `notification_conflict` | This alert is already saved with other values. A person must review it. |
| `persistence_not_confirmed` | The database did not confirm the save. SQS tries again. |
| `processing_failed` | An unexpected error. Search the logs of the Lambda at that time. |
| `running_balance_mismatch` | A printed running balance does not fit its transaction. Nothing was saved. |
| `s3_object_not_found` | This version of the document is not in S3. It was deleted or replaced. |
| `sbi_card_unrecognized_row` | An SBI Card statement has a row that the reader does not know. Nothing was saved. |
| `sbi_card_unverified_tax` | The tax rows of an SBI Card statement do not match their charges. Nothing was saved. |
| `statement_in_progress` | Another run is working on this document. SQS tries again. |
| `statement_revision_conflict` | The statement is already saved with other content. A person must review it. |
| `statement_validation_failed` | The figures of the statement do not agree with each other. Nothing was saved. |
| `unsupported_account_opening_form` | This is an account opening form, not a statement. It can be archived. |
| `unsupported_emi_schedule` | This is a loan schedule in a layout that is not supported. |
| `unsupported_employment_document` | This is an employment document, not a salary slip. It can be archived. |
| `unsupported_interest_certificate` | This is an interest certificate, not a statement. It can be archived. |
| `unsupported_notification_path` | The alert is not in a folder that BookKeeper accepts. |
| `unsupported_notification_schema` | The alert has a version that BookKeeper does not know. Deploy the newest BookKeeper. |
| `unsupported_statement` | No reader knows this document. It needs a new reader, or it is not a statement. |

### Ledger

| Reason | Meaning |
|---|---|
| `access_denied` | AWS or the database denied access. Check the settings of the Lambda. |
| `aurora_connection_invalid_json` | The database settings of the Lambda are not valid JSON. Deploy the ledger again. |
| `aurora_connection_missing_fields` | The database settings of the Lambda have a missing field. Deploy the ledger again. |
| `aurora_probe_invalid_result` | The database gave an unexpected answer to a test query. |
| `aurora_probe_unavailable` | The database did not wake up or could not be reached in time. Check the NAT instance and Aurora. |
| `both_used` | An alert and its statement row are both in the ledger and both are used. A person must review them. |
| `category_missing` | The code uses a category that is not in ledger.categories. A migration is missing. |
| `counted_twice` | A payment is in the ledger twice. |
| `database_busy` | A lock or a deadlock stopped the statement on every attempt. Run the ledger again. |
| `database_error` | The database refused a statement. The end of the reason is the SQL state. |
| `database_request_failed` | The request to the database was not accepted. See the cause. |
| `database_rule_broken` | A row breaks a rule of the database, such as a repeated or a missing value. |
| `database_timeout` | The database did not answer in time on every attempt. Run the ledger again. |
| `database_unavailable` | The database could not be reached. Check the NAT instance and Aurora. |
| `direction_unknown` | The source does not say if the money came in or went out. |
| `holding_without_units` | A holding in the demat statement has no units. |
| `interest_unclear` | The interest of a deposit could not be separated from its amount. |
| `invalid_event` | The Lambda received an event that it does not know. Nothing was started. |
| `invalid_rule_pattern` | A rule in ledger.category_rules has a pattern that is not valid. Correct the rule. |
| `login_failed` | The database refused the connection. Check the settings of the Lambda. |
| `out_of_memory` | The run needed more memory than the Lambda has. |
| `out_of_time` | The Lambda had too little time left for the next stage. Run the ledger again to continue. |
| `parts_do_not_add_up` | The parts of a payment do not add up to its amount. |
| `run_taken_over` | A newer start has taken over this run. Look at the newer run. |
| `source_rows_missing` | The check found statement rows that are not in the ledger. The next run starts from the first stage. |
| `stage_missing` | The code changed during the run and does not have this stage any more. Abandon the run and start again. |
| `too_many_failed_records` | Too many records of this stage failed, so nothing of it was saved. This points to a mistake in the code. |
| `unexpected_error` | An unexpected error. Search the logs of the Lambda at that time. |

### NAT switch

| Reason | Meaning |
|---|---|
| `access_denied` | AWS denied access. Check the role of the Lambda. |
| `account_limit_reached` | The account may not start another instance. |
| `aws_request_failed` | AWS refused a request. The log line shows the place in the code. |
| `aws_unavailable` | AWS did not answer on every attempt. Send the event again. |
| `default_route_in_use` | A private subnet has a default route that the network stack does not know. A person must check it. |
| `invalid_event` | The Lambda received an event that it does not know. Nothing was changed. |
| `nat_instance_left` | CloudFormation could not delete the NAT instance. Delete it by hand, because it still costs money. |
| `nat_instance_missing` | A person deleted the instance. Send `NAT_OFF` and then `NAT_ON`. |
| `nat_route_missing` | The NAT works, but a private subnet does not use it. Send `NAT_OFF` and then `NAT_ON`. |
| `nat_setup_failed` | The instance started, but did not report that it forwards traffic. The change was undone. Send `NAT_ON` again. |
| `nat_still_on` | The NAT should be gone, but still exists. Check what is running, then send `NAT_OFF`. |
| `nat_unhealthy` | The instance does not pass its health checks. Send `NAT_OFF` and then `NAT_ON`. |
| `network_template_outdated` | The network stack is older than this Lambda. Run **Deploy Personal Finance Network**. |
| `no_capacity` | AWS has no room for either size of the instance. Try again later. |
| `old_part_in_the_way` | Something of an earlier NAT still has the same name or route. Delete it by hand. |
| `other_egress_mode` | The network uses a NAT gateway. This Lambda does not change that. |
| `out_of_time` | The 15 minutes were over. CloudFormation continues, so send the event again to see the result. |
| `stack_missing` | The network stack does not exist. Deploy the network. |
| `stack_needs_repair` | The network stack is in a state that accepts no update. Repair it in CloudFormation. |
| `stack_update_failed` | CloudFormation undid the change for another reason. See the events of the network stack. |
| `unexpected_error` | An unexpected error. The log line shows its type and place. |
