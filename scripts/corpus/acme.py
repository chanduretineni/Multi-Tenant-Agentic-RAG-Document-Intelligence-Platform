"""Acme Corp demo documents (tenant ``acme_corp``)."""

from __future__ import annotations

from scripts.corpus.render import DocSpec, sec

T = "acme_corp"

SECURITY = DocSpec(
    tenant_id=T,
    slug="acme-information-security-policy",
    title="Acme Corp Information Security Policy",
    allowed_roles=("employee", "hr_admin", "legal"),
    sections=(
        sec(
            "Acme Corp Information Security Policy",
            [
                (
                    "1. Purpose",
                    "This policy defines the baseline security controls that every Acme Corp employee, "
                    "contractor and system must follow. It supports the company information security "
                    "program and is owned by the Chief Information Security Officer.",
                ),
                (
                    "2. Scope",
                    "The policy applies to all corporate laptops, servers, cloud accounts, mobile devices "
                    "and third-party services that store or process Acme Corp data.\n\n"
                    "Policy identifiers use the format POL-SEC-NNN. Each identifier is a separate, "
                    "independently enforceable control with its own review owner.",
                ),
                (
                    "3. Document Control",
                    "Version 4.2, approved by the Security Steering Committee. The policy is reviewed "
                    "annually and after every material security incident.",
                ),
            ],
        ),
        sec(
            "Authentication and Passwords",
            [
                (
                    "POL-SEC-014 User Password Rotation",
                    "POL-SEC-014: User passwords must be rotated every 90 days.\n\n"
                    "POL-SEC-014 minimum length: passwords must be at least 14 characters long.\n\n"
                    "Reuse of the previous 12 passwords is not permitted for standard user accounts.",
                ),
                (
                    "POL-SEC-015 Privileged Account Passwords",
                    "POL-SEC-015: Administrator passwords must be rotated every 30 days.\n\n"
                    "Administrator passwords must be at least 20 characters long and stored in the "
                    "approved password vault only.",
                ),
                (
                    "POL-SEC-016 Guest Network Passwords",
                    "POL-SEC-016: Guest wireless passwords must be rotated every 7 days.\n\n"
                    "Guest passwords must be at least 10 characters long and are never shared by email.",
                ),
            ],
            [
                ("sec-014-rotation", "POL-SEC-014: User passwords must be rotated every 90 days"),
                ("sec-014-min-length", "POL-SEC-014 minimum length: passwords must be at least 14"),
            ],
        ),
        sec(
            "Service Accounts and Secrets",
            [
                (
                    "POL-SEC-018 Shared Mailbox Passwords",
                    "POL-SEC-018: Shared mailbox passwords must be rotated every 120 days.\n\n"
                    "Shared mailbox passwords must be at least 16 characters long.",
                ),
                (
                    "POL-SEC-019 Service Account Secret Rotation",
                    "POL-SEC-019: Service account secrets must be rotated every 180 days.\n\n"
                    "Service account secrets must never be embedded in source code and must be issued "
                    "from the central secrets manager.",
                ),
                (
                    "POL-SEC-020 CI Pipeline Tokens",
                    "POL-SEC-020: CI pipeline tokens must be rotated every 45 days.\n\n"
                    "CI tokens are scoped to a single repository and are revoked when a pipeline is "
                    "decommissioned.",
                ),
            ],
            [
                (
                    "sec-019-rotation",
                    "POL-SEC-019: Service account secrets must be rotated every 180 days",
                ),
            ],
        ),
        sec(
            "Remote Access and Endpoint Protection",
            [
                (
                    "POL-SEC-021 Multi-Factor Authentication for Remote Access",
                    "POL-SEC-021: Multi-factor authentication is required for all remote access.\n\n"
                    "Remote access to corporate systems is only permitted through the managed VPN with "
                    "an authenticator app or hardware security key.",
                ),
                (
                    "POL-SEC-022 Disk Encryption",
                    "POL-SEC-022: All laptops must use full-disk encryption with AES-256.\n\n"
                    "Encryption status is verified daily by the endpoint management agent.",
                ),
                (
                    "POL-SEC-023 Administrator Console Re-authentication",
                    "POL-SEC-023: Multi-factor re-authentication is required every 12 hours for "
                    "administrator consoles.\n\n"
                    "POL-SEC-024: Removable media must use hardware encryption and be registered "
                    "with IT before first use.",
                ),
            ],
            [
                (
                    "sec-021-mfa",
                    "POL-SEC-021: Multi-factor authentication is required for all remote access",
                ),
                (
                    "sec-022-encryption",
                    "POL-SEC-022: All laptops must use full-disk encryption with AES-256",
                ),
            ],
        ),
        sec(
            "Incident Response and Breach Reporting",
            [
                (
                    "POL-SEC-025 Incident Reporting",
                    "POL-SEC-025: Employees must report suspected security incidents within 24 hours.\n\n"
                    "Reports are made through the security hotline or the incident portal.",
                ),
                (
                    "POL-SEC-026 Customer Breach Notification",
                    "POL-SEC-026: Affected customers must be notified within 72 hours of a confirmed "
                    "data breach.\n\n"
                    "The Legal department approves all external breach notices before release.",
                ),
                (
                    "POL-SEC-027 Internal Escalation",
                    "POL-SEC-027: Severity 1 incidents must be escalated to the CISO within 4 hours.\n\n"
                    "Severity 2 incidents are escalated to the security manager within 24 hours.",
                ),
            ],
            [
                (
                    "sec-025-reporting",
                    "POL-SEC-025: Employees must report suspected security incidents within 24 hours",
                ),
                (
                    "sec-026-breach-notice",
                    "POL-SEC-026: Affected customers must be notified within 72 hours",
                ),
            ],
        ),
        sec(
            "Exceptions and Review",
            [
                (
                    "Exceptions",
                    "Exceptions to any POL-SEC control require written approval from the CISO and expire "
                    "after 6 months unless renewed.",
                ),
                (
                    "Enforcement",
                    "Violations may result in access suspension and disciplinary action under the "
                    "Employee Handbook.",
                ),
                (
                    "Review",
                    "The Security Steering Committee reviews this policy every 12 months.",
                ),
            ],
        ),
    ),
)

HANDBOOK = DocSpec(
    tenant_id=T,
    slug="acme-employee-handbook",
    title="Acme Corp Employee Handbook",
    allowed_roles=("employee", "hr_admin", "legal"),
    sections=(
        sec(
            "Acme Corp Employee Handbook",
            [
                (
                    "Welcome",
                    "Welcome to Acme Corp. This handbook summarizes the working policies that apply to all "
                    "employees. Policy identifiers use the format POL-HR-NNN.",
                ),
                (
                    "Common Acronyms",
                    "PTO means paid time off. FSA means flexible spending account. EAP means employee "
                    "assistance program. HRBP means human resources business partner.",
                ),
            ],
        ),
        sec(
            "Paid Time Off",
            [
                (
                    "POL-HR-001 PTO Accrual",
                    "POL-HR-001: Full-time employees accrue PTO at 1.67 days per month, 20 days per year.\n\n"
                    "Unused PTO of up to 5 days carries over into the next calendar year.",
                ),
                (
                    "POL-HR-002 Sick Leave",
                    "POL-HR-002: Full-time employees accrue sick leave at 0.83 days per month, 10 days "
                    "per year.\n\n"
                    "Sick leave does not carry over and is not paid out at termination.",
                ),
                (
                    "POL-HR-003 Parental Leave",
                    "POL-HR-003: Primary caregivers receive 16 weeks of paid parental leave; secondary "
                    "caregivers receive 6 weeks.",
                ),
            ],
            [
                (
                    "hr-001-pto-accrual",
                    "POL-HR-001: Full-time employees accrue PTO at 1.67 days per month",
                ),
            ],
        ),
        sec(
            "Remote Work",
            [
                (
                    "POL-HR-005 Remote Work Eligibility",
                    "POL-HR-005: Eligible employees may work remotely up to 3 days per week with "
                    "manager approval.",
                ),
                (
                    "POL-HR-006 Home Office Stipend",
                    "POL-HR-006: Remote employees receive a one-time home office stipend of $400.\n\n"
                    "Further equipment purchases require pre-approval from the manager.",
                ),
                (
                    "Security While Remote",
                    "Remote employees must follow the Information Security Policy, including multi-factor "
                    "authentication and full-disk encryption.",
                ),
            ],
            [
                (
                    "hr-005-remote",
                    "POL-HR-005: Eligible employees may work remotely up to 3 days per week",
                ),
            ],
        ),
        sec(
            "Expenses and Reimbursement",
            [
                (
                    "POL-HR-007 Expense Receipts",
                    "POL-HR-007: Expense receipts are required for any expense above $75.\n\n"
                    "Expense reports must be submitted within 30 days of the expense date.",
                ),
                (
                    "POL-HR-008 Travel Pre-Approval",
                    "POL-HR-008: Travel requires manager pre-approval for any trip costing above $1,500.\n\n"
                    "Trips costing $1,500 or less may be booked directly through the travel portal.",
                ),
                (
                    "POL-HR-009 Meal Allowance",
                    "POL-HR-009: The daily meal allowance during travel is $60, and receipts are "
                    "required for any meal above $25.",
                ),
            ],
            [
                (
                    "hr-007-receipts",
                    "POL-HR-007: Expense receipts are required for any expense above $75",
                ),
                (
                    "hr-008-travel",
                    "POL-HR-008: Travel requires manager pre-approval for any trip costing above $1,500",
                ),
            ],
        ),
        sec(
            "Benefits",
            [
                (
                    "POL-HR-010 Flexible Spending Account",
                    "POL-HR-010: FSA contributions are limited to $3,200 per plan year and unused funds "
                    "above $640 are forfeited.",
                ),
                (
                    "POL-HR-011 Employee Assistance Program",
                    "POL-HR-011: The EAP provides up to 8 confidential counselling sessions per issue "
                    "at no cost to the employee.",
                ),
                (
                    "Health Coverage",
                    "Health, dental and vision coverage starts on the first day of the month following "
                    "the hire date.",
                ),
            ],
            [
                ("hr-010-fsa", "POL-HR-010: FSA contributions are limited to $3,200 per plan year"),
                (
                    "hr-011-eap",
                    "POL-HR-011: The EAP provides up to 8 confidential counselling sessions",
                ),
            ],
        ),
        sec(
            "Learning and Development",
            [
                (
                    "POL-HR-012 Tuition Reimbursement",
                    "POL-HR-012: Tuition reimbursement is capped at $5,000 per calendar year and "
                    "requires manager pre-approval.",
                ),
                (
                    "POL-HR-013 Conference Attendance",
                    "POL-HR-013: Conference attendance above $2,000 in total cost requires director "
                    "pre-approval.",
                ),
                (
                    "Training Hours",
                    "Employees are expected to complete 16 hours of professional development each year.",
                ),
            ],
        ),
        sec(
            "Conduct and Conflicts of Interest",
            [
                (
                    "Code of Conduct",
                    "Employees must act with integrity, respect colleagues and comply with all applicable "
                    "laws and company policies.",
                ),
                (
                    "POL-HR-015 Gifts",
                    "POL-HR-015: Gifts from vendors with a value above $100 must be reported to "
                    "Compliance within 5 business days.",
                ),
                (
                    "Reporting Concerns",
                    "Concerns may be raised with a manager, the HRBP or the anonymous ethics line.",
                ),
            ],
        ),
        sec(
            "Offboarding and Acknowledgment",
            [
                (
                    "Offboarding",
                    "Departing employees return all equipment on their last day. Access is revoked "
                    "within 24 hours of the separation date.",
                ),
                (
                    "Acknowledgment",
                    "Every employee confirms annually that they have read this handbook.",
                ),
            ],
        ),
    ),
)

COMPENSATION = DocSpec(
    tenant_id=T,
    slug="acme-compensation-and-disciplinary-policy",
    title="Acme Corp Compensation and Disciplinary Policy",
    allowed_roles=("hr_admin",),
    sections=(
        sec(
            "Acme Corp Compensation and Disciplinary Policy",
            [
                (
                    "Purpose",
                    "This confidential policy sets salary bands, bonus rules and disciplinary steps. "
                    "Access is limited to HR administrators.",
                ),
                (
                    "Confidentiality",
                    "Individual compensation data must not be shared outside HR, Finance and the "
                    "approving manager.",
                ),
            ],
        ),
        sec(
            "Salary Bands",
            [
                (
                    "POL-HR-031 Salary Bands",
                    "POL-HR-031: Band E3 salary range is $95,000 to $120,000.\n\n"
                    "POL-HR-031 band E4 salary range is $120,001 to $150,000 and band E5 is "
                    "$150,001 to $185,000.",
                ),
                (
                    "POL-HR-036 Band Exceptions",
                    "POL-HR-036: Offers above the band maximum require CHRO approval and cannot exceed "
                    "the maximum by more than 10%.",
                ),
                (
                    "POL-HR-037 Contractor Rates",
                    "POL-HR-037: Contractor hourly rates are capped at $95 per hour without VP approval.",
                ),
            ],
            [
                ("hr-031-band-e3", "POL-HR-031: Band E3 salary range is $95,000 to $120,000"),
                ("hr-031-band-e4", "POL-HR-031 band E4 salary range is $120,001 to $150,000"),
            ],
        ),
        sec(
            "Bonuses and Merit Increases",
            [
                (
                    "POL-HR-033 Annual Bonus Target",
                    "POL-HR-033: The annual bonus target for band E3 is 8% of base salary.",
                ),
                (
                    "POL-HR-034 Merit Increase Cap",
                    "POL-HR-034: Merit increases are capped at 6% of base salary per review cycle.",
                ),
                (
                    "POL-HR-035 Promotion Increase",
                    "POL-HR-035: Promotion increases are capped at 12% of base salary and take effect "
                    "on the first day of the next pay period.",
                ),
            ],
            [
                ("hr-034-merit-cap", "POL-HR-034: Merit increases are capped at 6% of base salary"),
            ],
        ),
        sec(
            "Disciplinary Process",
            [
                (
                    "POL-HR-032 Disciplinary Steps",
                    "POL-HR-032: Disciplinary action proceeds in four steps: verbal warning, written "
                    "warning, final written warning, termination.\n\n"
                    "A final written warning includes a performance improvement plan of 30 days.",
                ),
                (
                    "POL-HR-038 Attendance Warnings",
                    "POL-HR-038: Three unexcused absences in 90 days trigger a written warning.",
                ),
                (
                    "POL-HR-039 Immediate Termination",
                    "POL-HR-039: Gross misconduct permits termination without prior warnings after "
                    "an HR investigation of no more than 10 business days.",
                ),
            ],
            [
                (
                    "hr-032-steps",
                    "POL-HR-032: Disciplinary action proceeds in four steps: verbal warning",
                ),
                (
                    "hr-032-pip",
                    "A final written warning includes a performance improvement plan of 30",
                ),
            ],
        ),
        sec(
            "Appeals and Records",
            [
                (
                    "Appeals",
                    "Employees may appeal a disciplinary decision to the CHRO within 5 business days "
                    "of written notice.",
                ),
                (
                    "Records",
                    "Disciplinary records are kept in the personnel file for the duration of employment "
                    "plus 6 years.",
                ),
            ],
        ),
    ),
)

MSA = DocSpec(
    tenant_id=T,
    slug="acme-vendor-msa-northwind",
    title="Acme Corp Master Services Agreement with Northwind",
    allowed_roles=("legal",),
    sections=(
        sec(
            "Master Services Agreement MSA-2024-0117",
            [
                (
                    "Parties",
                    "MSA-2024-0117 is made between Acme Corp (Customer) and Northwind Logistics Ltd "
                    "(Supplier) and governs all statements of work signed under it.",
                ),
                (
                    "Definitions",
                    "Services means the logistics and warehouse management services described in a "
                    "statement of work. Customer Data means all data Acme Corp provides to Supplier.",
                ),
                (
                    "Term",
                    "The agreement starts on 1 March 2024 and continues for an initial term of 36 months.",
                ),
            ],
            [("msa-id", "MSA-2024-0117 is made between Acme Corp (Customer)")],
        ),
        sec(
            "Services and Service Levels",
            [
                (
                    "§5.1 Availability Service Level",
                    "§5.1: Supplier shall provide 99.9% monthly availability of the Services.\n\n"
                    "Availability excludes scheduled maintenance of up to 4 hours per month.",
                ),
                (
                    "§5.2 Service Credits",
                    "§5.2: If availability falls below 99.9% but not below 99.5%, Supplier shall credit "
                    "5% of the monthly fee.",
                ),
                (
                    "§5.3 Chronic Failure",
                    "§5.3: If availability falls below 99.0% in any 3 months of a 12-month period, "
                    "Customer may terminate for cause.",
                ),
            ],
            [("msa-sla", "§5.1: Supplier shall provide 99.9% monthly availability")],
        ),
        sec(
            "Fees and Payment",
            [
                (
                    "§6.1 Fees",
                    "§6.1: Customer shall pay the fees in each statement of work within 45 days of "
                    "receiving a valid invoice.",
                ),
                (
                    "§6.2 Late Payment",
                    "§6.2: Overdue amounts accrue interest at 1% per month.",
                ),
                (
                    "§6.3 Price Changes",
                    "§6.3: Supplier may increase fees once per year by no more than 3% with 90 days "
                    "written notice.",
                ),
            ],
        ),
        sec(
            "Data Protection and Security",
            [
                (
                    "§8.1 Data Processing",
                    "§8.1: Supplier shall process Customer Data only on documented instructions from "
                    "Customer.",
                ),
                (
                    "§8.2 Breach Notice to Customer",
                    "§8.2: Supplier must notify Customer of a personal data breach within 72 hours "
                    "of becoming aware of it.",
                ),
                (
                    "§8.3 Sub-processor Incidents",
                    "§8.3: Supplier must notify Customer of a sub-processor security incident within "
                    "48 hours of becoming aware of it.",
                ),
            ],
            [
                (
                    "msa-breach-notice",
                    "§8.2: Supplier must notify Customer of a personal data breach within 72 hours",
                ),
            ],
        ),
        sec(
            "Limitation of Liability",
            [
                (
                    "§9.1 Exclusion",
                    "§9.1: Neither party is liable for indirect or consequential loss.",
                ),
                (
                    "§9.2 General Liability Cap",
                    "§9.2: Supplier's total liability under this agreement is capped at the fees paid "
                    "in the preceding 12 months, not exceeding $2,500,000.",
                ),
                (
                    "§9.3 Data Breach Liability Cap",
                    "§9.3: Supplier's liability for a personal data breach is capped at $5,000,000.\n\n"
                    "§9.4: Supplier's liability for intellectual property infringement is capped at "
                    "$1,000,000.",
                ),
            ],
            [
                (
                    "msa-liability-cap",
                    "§9.2: Supplier's total liability under this agreement is capped at the fees paid",
                ),
                ("msa-liability-cap-amount", "not exceeding $2,500,000"),
            ],
        ),
        sec(
            "Term and Termination",
            [
                (
                    "§11.3 Termination for Cause",
                    "§11.3: Either party may terminate for material breach not cured within 30 days of "
                    "written notice.",
                ),
                (
                    "§11.4 Termination for Convenience",
                    "§11.4: Customer may terminate for convenience on 60 days written notice.\n\n"
                    "Supplier may terminate for convenience only on 180 days written notice.",
                ),
                (
                    "§11.5 Transition Assistance",
                    "§11.5: Supplier shall provide transition assistance for up to 90 days after "
                    "termination.",
                ),
            ],
            [
                (
                    "msa-termination-notice",
                    "§11.4: Customer may terminate for convenience on 60 days written notice",
                ),
            ],
        ),
        sec(
            "General Provisions",
            [
                (
                    "§13.1 Governing Law",
                    "This agreement is governed by the laws of the State of New York.",
                ),
                (
                    "§13.2 Notices",
                    "Notices must be sent in writing to the legal contacts named in the first "
                    "statement of work.",
                ),
                (
                    "§13.3 Entire Agreement",
                    "This agreement and its statements of work are the entire agreement between the parties.",
                ),
            ],
        ),
    ),
)

RETENTION = DocSpec(
    tenant_id=T,
    slug="acme-data-retention-and-privacy-policy",
    title="Acme Corp Data Retention and Privacy Policy",
    allowed_roles=("employee", "legal"),
    sections=(
        sec(
            "Acme Corp Data Retention and Privacy Policy",
            [
                (
                    "Purpose",
                    "This policy sets how long Acme Corp keeps records and how personal data requests "
                    "are handled. Identifiers use the format POL-PRV-NNN.",
                ),
                (
                    "Scope",
                    "It applies to paper and electronic records in all Acme Corp systems.",
                ),
            ],
        ),
        sec(
            "Record Retention Schedule",
            [
                (
                    "POL-PRV-003 Financial Records",
                    "POL-PRV-003: Financial records must be retained for 7 years.\n\n"
                    "The retention period starts at the end of the financial year in which the record "
                    "was created.",
                ),
                (
                    "POL-PRV-005 Payroll Records",
                    "POL-PRV-005: Payroll records must be retained for 6 years.",
                ),
                (
                    "POL-PRV-006 Contract Records",
                    "POL-PRV-006: Signed contracts must be retained for 10 years after expiry.",
                ),
            ],
            [("prv-003-financial", "POL-PRV-003: Financial records must be retained for 7 years")],
        ),
        sec(
            "Log Retention",
            [
                (
                    "POL-PRV-004 Application Log Retention",
                    "POL-PRV-004: Application logs must be retained for 13 months.",
                ),
                (
                    "POL-PRV-007 Security Audit Logs",
                    "POL-PRV-007: Security audit logs must be retained for 25 months.",
                ),
                (
                    "POL-PRV-008 Access Logs",
                    "POL-PRV-008: Badge access logs must be retained for 90 days.",
                ),
            ],
            [("prv-004-logs", "POL-PRV-004: Application logs must be retained for 13 months")],
        ),
        sec(
            "Personal Data Requests",
            [
                (
                    "POL-PRV-009 GDPR Article 17 Erasure",
                    "POL-PRV-009: Erasure requests under GDPR Art. 17 must be completed within 30 days.\n\n"
                    "Erasure may be refused where records must be kept for a legal obligation.",
                ),
                (
                    "POL-PRV-010 GDPR Article 15 Access",
                    "POL-PRV-010: Access requests under GDPR Art. 15 must be answered within 30 days.",
                ),
                (
                    "POL-PRV-011 GDPR Article 20 Portability",
                    "POL-PRV-011: Portability requests under GDPR Art. 20 must be fulfilled within 45 "
                    "days.",
                ),
            ],
            [
                (
                    "prv-009-erasure",
                    "POL-PRV-009: Erasure requests under GDPR Art. 17 must be completed within 30 days",
                ),
            ],
        ),
    ),
)

DOCS: tuple[DocSpec, ...] = (SECURITY, HANDBOOK, COMPENSATION, MSA, RETENTION)
