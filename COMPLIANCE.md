# Ecomr Compliance Tracker

Working compliance checklist from the **Ecomr platform roadmap (12 Dec 2026)**. Not legal advice.
Every `Build` item tracks where it lives in code and its current status. Every `Confirm` item is listed under **Open legal questions** for the lawyer or CA without guessing the answer.

---

## Build Items

### 1. Platform-wide: intermediary and cyber-security rules (IT Act Section 79 & IT Rules)
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Terms of use, privacy policy, and acceptable-use policy shown at sign-up, with acceptance stored per user and per version | Implemented (Phase 2) | `ecomr_app/models.py` (`PolicyAcceptance`), `ecomr_app/routes/compliance.py` | Stores `user_id`, `doc_type`, `version`, `accepted_at`, `ip_address`. |
| Named grievance officer, report-abuse button on every hosted page/AI output, and takedown queue with IT Rules deadline timers | Implemented (Phase 2) | `ecomr_app/models.py` (`AbuseReport`), `ecomr_app/routes/compliance.py`, `ecomr_app/templates/admin.html` | Configurable grievance officer in settings; report-abuse endpoint + admin takedown queue with deadline timer. |
| CERT-In logging (rolling 180-day logs, India copy, India NTP sync, incident-reporting runbook) | Partial | `ecomr_app/models.py` (`AuditLog`), `ops/certin_runbook.md` (planned) | App audit log implemented; infra 180-day retention + India NTP setup pending production deploy. |
| Subscriber records (validated name, address, contact, email, IP retained 5 years after account end) | Partial | `ecomr_app/models.py` (`User`, `SubscriberRetentionRecord`) | Schema ready; 5-year post-closure archive job pending production deploy. |

### 2. Websites and domains
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Domains registered via GoDaddy reseller API in customer's own name; transfer-out available anytime | Pending (Phase 2/3) | — | Awaits GoDaddy API Reseller integration. |
| Screening of new sites for phishing, brand/bank impersonation, and prohibited content before going live | Pending (Phase 2/3) | — | Planned pre-publish screening hook. |

### 3. Online stores and payments
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Store templates show seller's legal name, address, GSTIN, return/refund policy, grievance contact | Pending (Phase 3) | — | Required for Consumer Protection (E-Commerce) Rules. |
| Payments only through Razorpay sub-merchant accounts settling straight to each store's bank (KET never holds store customer money) | Pending (Phase 3) | `ecomr_app/routes/studio.py` (test payments in Phase 2) | Phase 2 uses test payments for AI credits; Razorpay sub-merchant split goes live in Phase 3. |
| Prohibited and restricted goods list; regulated categories (medicines, contact lenses/medical devices, food, cosmetics) require seller licence upload before listing | Pending (Phase 3) | — | — |
| **Do not build yet:** shared multi-seller marketplace | Enforced | — | Intentionally excluded to avoid marketplace e-commerce entity duties. |

### 4. AI Studio media
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Every AI image and video carries a visible "AI-generated" label and EXIF metadata (IT Rules amendment, 20 Feb 2026) | Implemented | `ai_studio_stage1/labeling.py`, `ecomr_app/worker.py` | Embeds EXIF `Software`/`ImageDescription` + visible corner badge on every output. |
| Moderation of inputs and outputs (block unconsented faces, celebrity likeness, third-party trademarks/logos, nudity, deepfakes) | Implemented (Phase 2 rule hook) | `ecomr_app/moderation.py`, `ecomr_app/worker.py` | Blocks disallowed prompt terms & unconsented selfie uploads; pluggable for vision moderation model before outside launch. |
| User confirms ownership/rights to every upload at upload time, stored with the job | Implemented (Phase 2) | `ecomr_app/models.py` (`AIJob.rights_confirmed`), `ecomr_app/routes/studio.py` | Hard-rejected (HTTP 400) if `rights_confirmed` is not explicitly true. |
| Licence field per model in model catalogue; non-commercial models never offered for paid work | Implemented | `ai_studio_stage1/models.json`, `ecomr_app/models.py` (`AIModel.licence`, `commercial_use_allowed`) | Enforced in both Stage 1 runner and Phase 2 job submission. |

### 5. Mail, SMS & WhatsApp
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| User is sender of every message; marketing mail needs recorded consent and unsubscribe link | Pending (Phase 2 BYO mail) | — | — |
| SMS only via TRAI DLT-registered templates; WhatsApp only to opted-in numbers | Pending (Phase 2/3) | — | — |

### 6. Shipping and Ecomr Logistics (Phases 3–5)
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Booking terms making KET the store's booking agent and naming courier/docked partner as carrier on every label and tracking page | Pending (Phase 3–5) | — | — |
| COD settles straight from courier to store; KET never holds parcels or COD cash | Pending (Phase 3–5) | — | — |
| Courier prohibited/dangerous goods check at booking; e-way bills in store's name as consignor | Pending (Phase 3–5) | — | — |

### 7. Data protection (DPDP)
| Item | Status | Code Location | Notes |
| --- | --- | --- | --- |
| Data processing agreement accepted by every store owner; consent records with dates | Implemented (Phase 2) | `ecomr_app/models.py` (`PolicyAcceptance`), `ecomr_app/routes/compliance.py` | Versioned acceptance log with UTC timestamps. |
| Deletion on request & breach-notification runbook | Partial | `ecomr_app/routes/compliance.py` (`POST /api/compliance/delete-request`) | Deletion request endpoint implemented; breach runbook pending legal sign-off. |
| 24-hour deletion of selfies (Studio files, user Drive, and backups) | Implemented (Phase 2) | `ecomr_app/models.py` (`AIJob.is_selfie`, `selfie_expires_at`), `ecomr_app/selfie_cleanup.py` | Requires explicit selfie consent, sets `selfie_expires_at = created_at + 24h`, and purges files via `purge_expired_selfies()`. |

---

## Open Legal Questions (Lawyer / CA — Do Not Guess)

1. **IT Rules takedown timelines:** Which exact IT Rules takedown deadlines apply to ecomr as of launch?
2. **GoDaddy reseller duties:** What abuse-handling and registrant-data obligations does the GoDaddy API Reseller Agreement impose on KET?
3. **GST e-commerce operator registration & store-owner contract split:** Must KET register as an e-commerce operator under GST even without collecting customer consideration? Can store-owner duties under the Consumer Protection (E-Commerce) Rules be fully placed on the store owner by contract?
4. **AI media copyright & personality rights:** Who holds copyright in AI Studio outputs between the user, KET, and the model provider? What personality-rights risk applies to virtual try-on and "Indian model" product images?
5. **Shipping & Ecomr Logistics carrier liability:** Exact wording of courier booking terms and docked-partner agreements so KET is not treated as a carrier.
6. **RBI payment aggregator rules (COD):** Before ecomr ever holds COD money for stores, obtain a legal opinion under the rewritten 2025 RBI Payment Aggregator rules.
7. **Phased DPDP Rules:** Which obligations under the phased DPDP Rules apply at launch?
8. **Documents to draft/review before outside users join:**
   - Draft: Terms of Use, Privacy Policy, Acceptable-Use Policy (incl. AI media), Seller Agreement, Data Processing Agreement, Courier Booking Terms, Docked-Partner Agreement.
   - Review partner terms: GoDaddy reseller agreement, Razorpay partner terms, WaveSpeed terms and per-model licences, courier contracts, Anthropic commercial terms, Shopify Partner Program Agreement (if listing an App Store app).
