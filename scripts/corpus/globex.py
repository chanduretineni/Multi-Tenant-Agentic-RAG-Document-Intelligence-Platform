"""Globex Inc demo documents (tenant ``globex_inc``).

Several identifiers deliberately collide with Acme Corp (POL-SEC-014, POL-SEC-019, POL-HR-031,
POL-PRV-003) but carry different thresholds, so tenant isolation errors are visible in answers.
"""

from __future__ import annotations

from scripts.corpus.render import DocSpec, sec

T = "globex_inc"

SECURITY = DocSpec(
    tenant_id=T,
    slug="globex-information-security-policy",
    title="Globex Inc Information Security Policy",
    allowed_roles=("employee", "hr_admin", "legal"),
    sections=(
        sec(
            "Globex Inc Information Security Policy",
            [
                (
                    "1. Purpose",
                    "This policy sets the minimum security controls for Globex Inc staff, contractors "
                    "and systems. It is maintained by the Security Governance team.",
                ),
                (
                    "2. Scope",
                    "It covers all Globex workstations, production environments, SaaS tools and mobile "
                    "devices that handle company or customer data.\n\n"
                    "Controls use the identifier format POL-SEC-NNN.",
                ),
                (
                    "3. Document Control",
                    "Version 2.7, approved by the Risk Committee and reviewed every 12 months.",
                ),
            ],
        ),
        sec(
            "Authentication and Passwords",
            [
                (
                    "POL-SEC-014 User Password Rotation",
                    "POL-SEC-014: User passwords must be rotated every 60 days.\n\n"
                    "POL-SEC-014 minimum length: passwords must be at least 12 characters long.\n\n"
                    "Users may not reuse any of their last 6 passwords.",
                ),
                (
                    "POL-SEC-015 Privileged Account Passwords",
                    "POL-SEC-015: Administrator passwords must be rotated every 45 days.\n\n"
                    "Administrator passwords must be at least 18 characters long.",
                ),
                (
                    "POL-SEC-016 Contractor Passwords",
                    "POL-SEC-016: Contractor passwords must be rotated every 30 days.\n\n"
                    "Contractor accounts expire automatically after 6 months.",
                ),
            ],
            [
                ("sec-014-rotation", "POL-SEC-014: User passwords must be rotated every 60 days"),
                ("sec-014-min-length", "POL-SEC-014 minimum length: passwords must be at least 12"),
            ],
        ),
        sec(
            "Service Accounts and Secrets",
            [
                (
                    "POL-SEC-018 Shared Mailbox Passwords",
                    "POL-SEC-018: Shared mailbox passwords must be rotated every 90 days.",
                ),
                (
                    "POL-SEC-019 Service Account Secret Rotation",
                    "POL-SEC-019: Service account secrets must be rotated every 365 days.\n\n"
                    "Service account secrets are issued by the platform team and are never stored in "
                    "source control.",
                ),
                (
                    "POL-SEC-020 Deployment Keys",
                    "POL-SEC-020: Deployment keys must be rotated every 90 days and are limited to one "
                    "environment each.",
                ),
            ],
            [
                (
                    "sec-019-rotation",
                    "POL-SEC-019: Service account secrets must be rotated every 365 days",
                ),
            ],
        ),
        sec(
            "Remote Access and Endpoints",
            [
                (
                    "POL-SEC-021 Remote Access Authentication",
                    "POL-SEC-021: Remote access requires a hardware security key.\n\n"
                    "SMS codes are not accepted as a second factor.",
                ),
                (
                    "POL-SEC-022 Device Encryption",
                    "POL-SEC-022: Laptops and phones must be encrypted with AES-128 or stronger.",
                ),
                (
                    "POL-SEC-023 Session Timeout",
                    "POL-SEC-023: Remote sessions must re-authenticate every 8 hours.",
                ),
            ],
            [
                ("sec-021-mfa", "POL-SEC-021: Remote access requires a hardware security key"),
            ],
        ),
        sec(
            "Incident Response",
            [
                (
                    "POL-SEC-025 Incident Reporting",
                    "POL-SEC-025: Employees must report suspected security incidents within 8 hours.",
                ),
                (
                    "POL-SEC-026 Customer Breach Notification",
                    "POL-SEC-026: Affected customers must be notified within 48 hours of a confirmed "
                    "data breach.",
                ),
                (
                    "POL-SEC-027 Regulator Notification",
                    "POL-SEC-027: Regulators must be notified within 72 hours of a confirmed data "
                    "breach.",
                ),
            ],
            [
                (
                    "sec-026-breach-notice",
                    "POL-SEC-026: Affected customers must be notified within 48 hours",
                ),
            ],
        ),
        sec(
            "Mobile Devices and Removable Media",
            [
                (
                    "POL-SEC-030 Mobile Device Management",
                    "POL-SEC-030: Personal phones that access Globex email must be enrolled in mobile "
                    "device management.\n\n"
                    "Unenrolled devices lose access after a 14 day grace period.",
                ),
                (
                    "POL-SEC-031 Removable Media",
                    "POL-SEC-031: USB storage is blocked by default and may be unblocked for up to "
                    "30 days with manager approval.",
                ),
                (
                    "Exceptions",
                    "Exceptions to POL-SEC controls require written approval from the Risk Committee.",
                ),
            ],
            [
                (
                    "sec-030-mdm",
                    "POL-SEC-030: Personal phones that access Globex email must be enrolled",
                ),
            ],
        ),
    ),
)

HANDBOOK = DocSpec(
    tenant_id=T,
    slug="globex-employee-handbook",
    title="Globex Inc Employee Handbook",
    allowed_roles=("employee", "hr_admin", "legal"),
    sections=(
        sec(
            "Globex Inc Employee Handbook",
            [
                (
                    "Welcome",
                    "This handbook describes working policies for Globex Inc employees. Identifiers use "
                    "the format POL-HR-NNN.",
                ),
                (
                    "Common Acronyms",
                    "PTO means paid time off. HSA means health savings account. EAP means employee "
                    "assistance program.",
                ),
            ],
        ),
        sec(
            "Paid Time Off",
            [
                (
                    "POL-HR-001 PTO Accrual",
                    "POL-HR-001: Full-time employees accrue PTO at 2.08 days per month, 25 days per year.\n\n"
                    "Unused PTO of up to 10 days carries over into the next calendar year.",
                ),
                (
                    "POL-HR-002 Sick Leave",
                    "POL-HR-002: Full-time employees accrue sick leave at 1.0 days per month, 12 days "
                    "per year.",
                ),
                (
                    "POL-HR-003 Parental Leave",
                    "POL-HR-003: All new parents receive 12 weeks of paid parental leave.",
                ),
            ],
            [
                (
                    "hr-001-pto-accrual",
                    "POL-HR-001: Full-time employees accrue PTO at 2.08 days per month",
                ),
            ],
        ),
        sec(
            "Hybrid Work",
            [
                (
                    "POL-HR-005 Hybrid Work Eligibility",
                    "POL-HR-005: Employees may work remotely up to 2 days per week.",
                ),
                (
                    "POL-HR-006 Home Office Stipend",
                    "POL-HR-006: Remote employees receive a one-time home office stipend of $250.",
                ),
                (
                    "Security While Remote",
                    "Remote employees must use the managed VPN and follow the Information Security Policy.",
                ),
            ],
        ),
        sec(
            "Expenses and Travel",
            [
                (
                    "POL-HR-007 Expense Receipts",
                    "POL-HR-007: Expense receipts are required for any expense above $50.\n\n"
                    "Expense reports must be submitted within 14 days of the expense date.",
                ),
                (
                    "POL-HR-008 Travel Pre-Approval",
                    "POL-HR-008: Travel requires manager pre-approval for any trip costing above $2,500.",
                ),
                (
                    "POL-HR-009 Meal Allowance",
                    "POL-HR-009: The daily meal allowance during travel is $75, and receipts are "
                    "required for any meal above $20.",
                ),
            ],
            [
                (
                    "hr-007-receipts",
                    "POL-HR-007: Expense receipts are required for any expense above $50",
                ),
                (
                    "hr-008-travel",
                    "POL-HR-008: Travel requires manager pre-approval for any trip costing above $2,500",
                ),
            ],
        ),
        sec(
            "Benefits",
            [
                (
                    "POL-HR-010 Health Savings Account",
                    "POL-HR-010: HSA employer contributions are $1,000 per year for individual coverage "
                    "and $2,000 for family coverage.",
                ),
                (
                    "POL-HR-011 Employee Assistance Program",
                    "POL-HR-011: The EAP provides up to 5 confidential counselling sessions per issue.",
                ),
                (
                    "Retirement",
                    "Globex matches 100% of 401(k) contributions up to 4% of eligible pay.",
                ),
            ],
            [
                ("hr-010-hsa", "POL-HR-010: HSA employer contributions are $1,000 per year"),
            ],
        ),
        sec(
            "Learning and Conduct",
            [
                (
                    "POL-HR-012 Tuition Reimbursement",
                    "POL-HR-012: Tuition reimbursement is capped at $3,000 per calendar year.",
                ),
                (
                    "POL-HR-015 Gifts",
                    "POL-HR-015: Gifts from vendors with a value above $50 must be reported to "
                    "Compliance within 10 business days.",
                ),
                (
                    "Code of Conduct",
                    "Employees must act ethically and comply with all laws and Globex policies.",
                ),
            ],
        ),
        sec(
            "Offboarding and Acknowledgment",
            [
                (
                    "Offboarding",
                    "Departing employees return all equipment on their last day and lose system access "
                    "at the end of that day.",
                ),
                (
                    "Acknowledgment",
                    "Employees acknowledge this handbook electronically at hire and every 2 years.",
                ),
            ],
        ),
    ),
)

COMPENSATION = DocSpec(
    tenant_id=T,
    slug="globex-compensation-and-disciplinary-policy",
    title="Globex Inc Compensation and Disciplinary Policy",
    allowed_roles=("hr_admin",),
    sections=(
        sec(
            "Globex Inc Compensation and Disciplinary Policy",
            [
                (
                    "Purpose",
                    "This confidential policy defines Globex salary bands, incentives and disciplinary "
                    "procedures for HR administrators.",
                ),
                (
                    "Confidentiality",
                    "Compensation data is restricted to HR, Finance and the approving manager.",
                ),
            ],
        ),
        sec(
            "Salary Bands",
            [
                (
                    "POL-HR-031 Salary Bands",
                    "POL-HR-031: Band G3 salary range is $85,000 to $105,000.\n\n"
                    "POL-HR-031 band G4 salary range is $105,001 to $135,000 and band G5 is "
                    "$135,001 to $170,000.",
                ),
                (
                    "POL-HR-036 Band Exceptions",
                    "POL-HR-036: Offers above the band maximum require CFO approval and cannot exceed "
                    "the maximum by more than 5%.",
                ),
                (
                    "POL-HR-037 Contractor Rates",
                    "POL-HR-037: Contractor hourly rates are capped at $80 per hour without director "
                    "approval.",
                ),
            ],
            [
                ("hr-031-band-g3", "POL-HR-031: Band G3 salary range is $85,000 to $105,000"),
                ("hr-031-band-g4", "POL-HR-031 band G4 salary range is $105,001 to $135,000"),
            ],
        ),
        sec(
            "Incentives",
            [
                (
                    "POL-HR-033 Annual Bonus Target",
                    "POL-HR-033: The annual bonus target for band G3 is 10% of base salary.",
                ),
                (
                    "POL-HR-034 Merit Increase Cap",
                    "POL-HR-034: Merit increases are capped at 4% of base salary per review cycle.",
                ),
                (
                    "POL-HR-035 Promotion Increase",
                    "POL-HR-035: Promotion increases are capped at 10% of base salary.",
                ),
            ],
            [
                ("hr-034-merit-cap", "POL-HR-034: Merit increases are capped at 4% of base salary"),
            ],
        ),
        sec(
            "Disciplinary Process",
            [
                (
                    "POL-HR-032 Disciplinary Steps",
                    "POL-HR-032: Disciplinary action proceeds in three steps: written warning, final "
                    "warning, termination.\n\n"
                    "A final warning includes a performance improvement plan of 60 days.",
                ),
                (
                    "POL-HR-038 Attendance Warnings",
                    "POL-HR-038: Five unexcused absences in 180 days trigger a written warning.",
                ),
                (
                    "POL-HR-039 Immediate Termination",
                    "POL-HR-039: Gross misconduct permits termination after an HR investigation of no "
                    "more than 15 business days.",
                ),
            ],
            [
                (
                    "hr-032-steps",
                    "POL-HR-032: Disciplinary action proceeds in three steps: written warning",
                ),
            ],
        ),
        sec(
            "Appeals and Records",
            [
                (
                    "Appeals",
                    "Employees may appeal a disciplinary decision to the VP People within 10 business "
                    "days of written notice.",
                ),
                (
                    "Records",
                    "Disciplinary records are kept for the duration of employment plus 3 years.",
                ),
            ],
        ),
    ),
)

SUPPLIER = DocSpec(
    tenant_id=T,
    slug="globex-supplier-agreement-initech",
    title="Globex Inc Supplier Agreement with Initech",
    allowed_roles=("legal",),
    sections=(
        sec(
            "Supplier Agreement SUP-2023-0442",
            [
                (
                    "Parties",
                    "SUP-2023-0442 is made between Globex Inc (Buyer) and Initech Systems LLC (Supplier) "
                    "for the supply of software maintenance services.",
                ),
                (
                    "Definitions",
                    "Deliverables means the software, updates and documentation supplied by Supplier. "
                    "Buyer Data means all data Globex provides to Supplier.",
                ),
                (
                    "Term",
                    "The agreement starts on 1 September 2023 and runs for an initial term of 24 months.",
                ),
            ],
            [("sup-id", "SUP-2023-0442 is made between Globex Inc (Buyer)")],
        ),
        sec(
            "Service Levels",
            [
                (
                    "§4.1 Availability",
                    "§4.1: Supplier shall provide 99.95% monthly availability of hosted components.",
                ),
                (
                    "§4.2 Service Credits",
                    "§4.2: If availability falls below 99.95% but not below 99.9%, Supplier shall "
                    "credit 3% of the monthly fee.",
                ),
                (
                    "§4.3 Support Response",
                    "§4.3: Supplier shall respond to severity 1 tickets within 30 minutes.",
                ),
            ],
            [("sup-sla", "§4.1: Supplier shall provide 99.95% monthly availability")],
        ),
        sec(
            "Fees and Invoicing",
            [
                (
                    "§5.1 Fees",
                    "§5.1: Buyer shall pay undisputed invoices within 30 days of receipt.",
                ),
                (
                    "§5.2 Late Payment",
                    "§5.2: Overdue amounts accrue interest at 1.5% per month.",
                ),
                (
                    "§5.3 Price Changes",
                    "§5.3: Supplier may increase fees once per year by no more than 2% with 120 days "
                    "written notice.",
                ),
            ],
        ),
        sec(
            "Intellectual Property",
            [
                (
                    "§6.1 Ownership",
                    "§6.1: Buyer owns all customizations created specifically for Buyer.",
                ),
                (
                    "§6.2 Licence",
                    "§6.2: Supplier grants Buyer a perpetual licence to use the Deliverables.",
                ),
                (
                    "§6.3 Infringement Indemnity",
                    "§6.3: Supplier shall indemnify Buyer against third-party intellectual property "
                    "claims up to $3,000,000.",
                ),
            ],
        ),
        sec(
            "Data Protection",
            [
                (
                    "§7.1 Processing",
                    "§7.1: Supplier shall process Buyer Data only for providing the Deliverables.",
                ),
                (
                    "§7.2 Breach Notice to Buyer",
                    "§7.2: Supplier must notify Buyer of a personal data breach within 48 hours of "
                    "becoming aware of it.",
                ),
                (
                    "§7.3 Sub-processor Incidents",
                    "§7.3: Supplier must notify Buyer of a sub-processor security incident within "
                    "24 hours of becoming aware of it.",
                ),
            ],
            [
                (
                    "sup-breach-notice",
                    "§7.2: Supplier must notify Buyer of a personal data breach within 48 hours",
                ),
            ],
        ),
        sec(
            "Limitation of Liability",
            [
                (
                    "§8.1 General Liability Cap",
                    "§8.1: Supplier's total liability under this agreement is capped at 200% of the "
                    "fees paid in the preceding 12 months, not exceeding $4,000,000.",
                ),
                (
                    "§8.2 Data Breach Liability Cap",
                    "§8.2: Supplier's liability for a personal data breach is capped at $8,000,000.",
                ),
                (
                    "§8.3 Exclusion",
                    "§8.3: Neither party is liable for lost profits or indirect loss.",
                ),
            ],
            [
                (
                    "sup-liability-cap",
                    "§8.1: Supplier's total liability under this agreement is capped at 200%",
                ),
            ],
        ),
        sec(
            "Term and Termination",
            [
                (
                    "§12.2 Termination for Cause",
                    "§12.2: Either party may terminate for material breach not cured within 45 days.",
                ),
                (
                    "§12.3 Termination for Convenience",
                    "§12.3: Buyer may terminate for convenience on 90 days written notice.\n\n"
                    "Supplier may terminate for convenience only on 240 days written notice.",
                ),
                (
                    "§12.4 Transition Assistance",
                    "§12.4: Supplier shall provide transition assistance for up to 120 days.",
                ),
            ],
            [
                (
                    "sup-termination-notice",
                    "§12.3: Buyer may terminate for convenience on 90 days written notice",
                ),
            ],
        ),
        sec(
            "General Provisions",
            [
                (
                    "§14.1 Governing Law",
                    "This agreement is governed by the laws of the State of Delaware.",
                ),
                (
                    "§14.2 Notices",
                    "Notices must be sent in writing to the legal contacts listed in Schedule 1.",
                ),
                (
                    "§14.3 Entire Agreement",
                    "This agreement and its schedules are the entire agreement between the parties.",
                ),
            ],
        ),
    ),
)

RETENTION = DocSpec(
    tenant_id=T,
    slug="globex-data-retention-and-privacy-policy",
    title="Globex Inc Data Retention and Privacy Policy",
    allowed_roles=("hr_admin", "legal"),
    sections=(
        sec(
            "Globex Inc Data Retention and Privacy Policy",
            [
                (
                    "Purpose",
                    "This policy defines how long Globex Inc keeps records and how personal data "
                    "requests are handled. Identifiers use the format POL-PRV-NNN.",
                ),
                (
                    "Audience",
                    "This policy is restricted to HR administrators and the Legal department.",
                ),
            ],
        ),
        sec(
            "Record Retention Schedule",
            [
                (
                    "POL-PRV-003 Financial Records",
                    "POL-PRV-003: Financial records must be retained for 5 years.\n\n"
                    "The retention period starts at the end of the financial year of creation.",
                ),
                (
                    "POL-PRV-005 Payroll Records",
                    "POL-PRV-005: Payroll records must be retained for 4 years.",
                ),
                (
                    "POL-PRV-006 Contract Records",
                    "POL-PRV-006: Signed contracts must be retained for 8 years after expiry.",
                ),
            ],
            [("prv-003-financial", "POL-PRV-003: Financial records must be retained for 5 years")],
        ),
        sec(
            "Log Retention",
            [
                (
                    "POL-PRV-004 Application Log Retention",
                    "POL-PRV-004: Application logs must be retained for 18 months.",
                ),
                (
                    "POL-PRV-007 Security Audit Logs",
                    "POL-PRV-007: Security audit logs must be retained for 36 months.",
                ),
                (
                    "POL-PRV-008 Access Logs",
                    "POL-PRV-008: Badge access logs must be retained for 180 days.",
                ),
            ],
            [("prv-004-logs", "POL-PRV-004: Application logs must be retained for 18 months")],
        ),
        sec(
            "Personal Data Requests",
            [
                (
                    "POL-PRV-009 GDPR Article 17 Erasure",
                    "POL-PRV-009: Erasure requests under GDPR Art. 17 must be completed within 21 days.",
                ),
                (
                    "POL-PRV-010 GDPR Article 15 Access",
                    "POL-PRV-010: Access requests under GDPR Art. 15 must be answered within 21 days.",
                ),
                (
                    "POL-PRV-011 GDPR Article 20 Portability",
                    "POL-PRV-011: Portability requests under GDPR Art. 20 must be fulfilled within 30 "
                    "days.",
                ),
            ],
            [
                (
                    "prv-009-erasure",
                    "POL-PRV-009: Erasure requests under GDPR Art. 17 must be completed within 21 days",
                ),
            ],
        ),
    ),
)

DOCS: tuple[DocSpec, ...] = (SECURITY, HANDBOOK, COMPENSATION, SUPPLIER, RETENTION)
