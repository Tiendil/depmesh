# Scanning

## Goal of the document

This document describes how a scan reconciles observed file versions with stored check records.

## Scope

This specification covers the state of the selected cache before and after a scan.
Running checkers and assigning completed results are out of scope.

## Visibility and currency

Invocations with the same resolved configuration root and cache root MUST share one set of records.
Changing either root MUST select independent records and a separate queue.

Only records whose check name appears in the active configuration are visible.
A scan MUST leave hidden records unchanged, including their queue positions.
Restoring a check definition MUST make its records visible again.
Filtering out a configured check or selecting a mode it lacks MUST NOT hide its records.

For each check name and ordered pair of paths, at most one record MAY be current.
A current record represents the versions last matched by a scan until another scan invalidates it.
A pending record MUST be current.
A completed record MAY be current or obsolete.
Removing a status from a check definition MUST preserve results with that status.

## Scan scope

A scan MUST [resolve the file selections](./config.md#resolving-file-selections) before accessing records.
With no participating checks, the scan MUST leave the cache untouched.
Each participating check's scope includes exactly the canonical pairs that [match its original file selection](./config.md#matching-a-pair-against-a-file-selection).
An unrestricted selection covers every stored pair of that check.

The scan MUST [discover pairs](./config.md#discovering-pairs-for-a-check) including previously stored pairs in scope and [observe their versions](./config.md#observing-check-pairs).
It MUST examine both endpoints of each previously current pair in scope, even if the pair no longer matches a rule.
For each restricted selection it MUST also examine selected paths referenced by any visible current record, even when the policy matches no pair.
It MUST NOT examine an out-of-scope counterpart solely to invalidate a record.

## Invalidation

A scan MUST invalidate a visible current record when either condition holds.

- An examined endpoint has become ineligible or its observed digest differs from the stored value, including a change to or from the missing value.
  This applies to either endpoint across all configured checks, even outside the scan scope.
- The record's pair is in scope and the relation's rules no longer connect the two endpoints.
  Omission by a filter or policy alone MUST NOT invalidate a record.

The scan MUST delete each invalidated pending record and remove it from the queue.
It MUST make an invalidated completed record obsolete and retain its result.
It MUST NOT replace a record outside the scan scope.

**Example:** A specification governs two implementations with pending records.
If the specification changes and a selector lists only that specification with policy `target`, the scan examines one file, deletes both pending records and queues no replacements.
If the selector instead lists one implementation, the scan also examines the specification and queues a replacement only for that implementation.

## Matching and reuse

For each discovered pair in scope, the scan MUST use [record identity](./config.md#check-record-identity) to determine the current record.

| Match | Effect |
|---|---|
| Current pending record | Preserve the record and its queue position. |
| Completed record | Make it current and reuse its result, including after a file revert. |
| No match | Create a current pending record with a fresh record ID and append it to the queue. |

A scan MUST preserve the record ID and timestamps of every retained record.
It MUST preserve each completed record's original status and optional report, even when the status is no longer configured.
It MUST NOT delete completed records or run checkers.

The queue MUST preserve the relative order of all surviving pending records across checks and scans.
New records MUST follow all previously pending records, including hidden ones.
Within a scan, new records MUST follow check declaration order and then lexicographic source and target order.

All record changes from a scan MUST take effect together.
If selection, observation or reconciliation fails, the records and queue order MUST remain unchanged.
Repeating a successful scan with unchanged inputs MUST leave the records and queue order unchanged.

## Scan statistics

The scan MUST count the current records matched in this scan by check and status, including unchanged and reactivated records.
It MUST distinguish participating checks with no matches from checks that did not participate.
It MUST count each distinct path examined for its version once across all checks.
It MUST report the number of new records and the number of pending records deleted across the entire scan, including invalidations outside its scope.
Making a result obsolete or current MUST NOT count as a removal or creation.
