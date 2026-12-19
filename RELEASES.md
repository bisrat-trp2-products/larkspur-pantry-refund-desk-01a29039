# Releases

Every commit below exists in this repo and was made by the harness bot during the named run.

| Version | Date (UTC) | Run | Order | Commit | Gate | Note |
|---|---|---|---|---|---|---|
| 1.0.0 | 2026-12-19 21:42 | 01a29039-3c53-769f-befb-b5c6d68d1c9f | larkspur-order-1@01a29039-3c53-769f-befb-b5c6d68d1c9f | e3f6012b27c4b31a255124b24535ad09dc86184a | cases 24/24 | coding-agent build (issue #1) |
| 1.1.0 | 2026-12-19 22:10 | 01a29039-3c53-769f-befb-b5c6d68d1c9f | larkspur-change-1 | 184619aa0002acd403fd0c823751f0162db9b4dd | pass 23/25 | change order (issue #2): R4: missing-item refunds over €20.00 now need Aoife's approval in #accounts before money moves (new rule, previously only the €300.00 limit applied), policy: added missing_item_approval_limit_cents 2000, policy.approval_rules: added accounts_missing_item_refund (Aoife, #accounts, missing_item, limit 2000, no approval at the limit), R5: spoiled items with a photo are refunded to the card instead of store credit, spoiled_item_remedy store_credit_with_photo -> card_refund_with_photo, packing_cutoff_thursday Tuesday 18:00 Europe/Dublin -> Tuesday 12:00 Europe/Dublin, R1 source text updated to show Thursday cutoff Tuesday 12:00, safety and defaults_to_confirm updated to match (spoiled refund needs photo, €20 missing-item approval, exact €20 assumed no approval) |
