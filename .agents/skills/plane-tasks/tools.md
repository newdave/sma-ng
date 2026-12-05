# Plane Cloud MCP resources and actions

- `workitem` (Work items) — list, list_archived, retrieve, retrieve_by_identifier, search, count, create, update, delete, archive, manage_assignee, manage_label
- `workitem_comment` (Work item comments) — list, retrieve, create, update, delete
- `workitem_activity` (Work item activity) — list, retrieve
- `workitem_attachment` (Work item attachments) — list, read, download_url, upload_from_url, delete
- `workitem_link` (Work item links) — list, retrieve, create, update, delete
- `workitem_subscriber` (Work item subscribers) — list, manage
- `workitem_relation` (Work item relations) — list, create, delete, list_definitions, create_definition, update_definition, delete_definition
- `work_log` (Work logs) — list, create, update, delete
- `workitem_type` (Work item types) — list, retrieve, resolve, create, update, delete, import_to_project
- `workitem_property` (Work item properties) — list, retrieve, create, update, delete, manage_type_properties, list_options, retrieve_option, create_option, update_option, delete_option, get_value, set_value, delete_value
- `project_estimate` (Project estimates) — retrieve, create, update, delete, link, list_points, create_points, update_point, delete_point
- `cycle` (Cycles) — list, retrieve, create, update, delete, list_workitems, manage_workitems, transfer_workitems, complete, archive, unarchive
- `module` (Modules) — list, retrieve, create, update, delete, list_workitems, manage_workitems, archive, unarchive
- `milestone` (Milestones) — list, retrieve, create, update, delete, list_workitems, manage_workitems
- `initiative` (Initiatives) — list, retrieve, create, update, delete, list_projects, add_projects, remove_projects, list_workitems, manage_workitems
- `release` (Releases) — list, retrieve, create, update, delete, get_changelog, update_changelog, list_workitems, manage_workitems
- `release_tag` (Release tags) — list, retrieve, create, update, delete
- `release_label` (Release labels) — list, create, update, delete, attach, detach
- `project` (Projects) — list, retrieve, create, update, delete, archive, unarchive, worklog_summary, get_features, update_features
- `state` (Workflow states) — list, retrieve, create, update, delete
- `label` (Labels) — list, retrieve, create, update, delete
- `member` (Members and roles) — me, list_workspace, list_project, list_roles, retrieve_role
- `workspace` (Workspace settings) — retrieve, get_features, update_features
- `intake` (Intake queue) — list, retrieve, create, update, delete
- `view` (Saved views) — list, retrieve, create, update, delete
- `dashboard` (Dashboards) — list, retrieve, create, update, delete, copy, list_widget_types, list_widgets, retrieve_widget, create_widget, update_widget, delete_widget, get_chart, get_charts
- `page` (Pages) — list, retrieve, create, update, archive, delete, set_collection, list_workitem_pages, attach_to_workitem, detach_from_workitem
- `collection` (Page collections) — list, retrieve, create, update, delete, list_pages, search_pages, add_pages, remove_page, list_members, add_member, update_member, remove_member
- `template` (Templates) — list, create, update, delete
- `customer` (Customers) — list, retrieve, create, update, delete, list_workitems, manage_workitems
- `customer_request` (Customer requests) — list, retrieve, create, update, delete
- `customer_property` (Customer properties) — list, retrieve, create, update, delete, get_values, set_values
- `get_pql_reference` (Query language) — Call directly with `detail="brief"` or `detail="full"` before writing PQL.

Use PQL for filtered counts/lists, incl. cycle and module membership queries. Resolve UUID-backed fields first. Epic: resolve Epic type via `workitem_type resolve`, use its UUID as `type_id` on work item, set children's `parent` to epic's work item UUID. To list children, pass filter like `childOf("ENG-42")` to `workitem list`.

## Lean-read details

- `group_by` and `sub_group_by` on `count` take grouping keys, not PQL fields: `state_id`, `state__group`, `priority`, `assignees__id`, `labels__id`, `type_id`, `cycle_id`, `milestone_id`, `issue_module__module_id`, `project_id`, `created_by`, `start_date`, `target_date`.
- Useful `fields`: `name,state` on one work item; `id,external_source,external_id` on project list. To show readable IDs from list, request `sequence_id` and `project`, join with each project's `identifier` from one `project list`.
- `cycle list_workitems` and `module list_workitems` take `pql` and `fields`. `milestone`, `release`, `initiative` `list_workitems` take neither; for IDs or names only, prefer `workitem list` with `pql='milestone = "<uuid>"'` and `fields`.
- For chart or summary, `dashboard get_charts` returns aggregates, not work items.
- Save query run repeatedly as `view` with its `pql`, so later sessions reuse it.
- Page templates are UI aid only: `page create` takes no template, send full body.

## PQL quick reference

- Fields: `priority` (`urgent`, `high`, `medium`, `low`, `none`), `stateGroup` (`backlog`, `unstarted`, `started`, `completed`, `cancelled`), `title ~`, `text ~`, `id = "ENG-11"`, `dueDate`, `startDate`, `createdAt`, `updatedAt`, and UUID fields `assignee`, `state`, `label`, `cycle`, `module`, `project`, `type`, `milestone`, `createdBy`, `mention`, `subscriber`.
- Functions: `currentUser()` (OAuth connections only; with access token use member UUID from `member me`), `openStates()`, `closedStates()`, `activeStates()`, `activeCycle()`, `today()`, `daysAgo(n)`, `daysFromNow(n)`, `startOfWeek()`. No date arithmetic.
- Predicates: `isOverdue()`, `hasNoAssignee()`, `isEpic()`, `hasChildren()`, `isTopLevel()`; relations `childOf("ENG-5")`, `parentOf`, `blockedBy`, `blocks`, `linkedTo`, `duplicateOf`.
- Custom properties: `cf["<property uuid>"] = "<value>"`; OPTION value is option UUID. Get ids with one `workitem_property list` call with no ids, match `display_name` locally, then `list_options`.
- Example: `stateGroup IN openStates() AND assignee = currentUser() AND isOverdue()`.

## Recipes

- Log time: `work_log create` with `duration` in minutes; `project worklog_summary` for totals.
- Set estimate: `project_estimate retrieve`, `list_points`, then `workitem update` with `estimate_point` set to point id.
- Set custom property: `workitem_property set_value` with value in property's own type; multi-value set replaces every value.
- Roll cycle over: `cycle complete` on ended cycle, then `transfer_workitems` with `new_cycle_id`; only unfinished items move.
- Group work: `manage_workitems` with `add_ids` / `remove_ids` on `cycle`, `module`, `milestone`, `release` or `initiative`; `initiative add_projects` for projects.
- Release notes: check `release list` and `release_tag list` first; `release_tag create` with `version` (e.g. `v1.2.0`), `release create` with `tag_id`, `manage_workitems`, then `update_changelog` with `description_html`.
- Notify someone: `workitem_comment create` with `@[<user uuid>]` inline in `comment_html`; bare `@name` notifies nobody. `workitem_subscriber manage` with `add_user_id` subscribes them.
- Reference material: `workitem_link create` with `title`; `workitem_attachment upload_from_url`, then `read` for images and text.
- History: `workitem_activity list` with small `per_page`.
- Charts: `dashboard list_widget_types`, `create`, `create_widget` with `pql`, then `get_charts`.
- Types and epics: `workitem_type resolve` (never duplicates), then `type_id` on `workitem create`.
- Customer asks: `customer create` (upserts), `customer_request create` with `workitem_ids`.
