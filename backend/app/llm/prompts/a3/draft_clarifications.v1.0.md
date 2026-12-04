---
role: REASONING
temperature: 0.3
response_model: EmailDraft
owner: a3-bid-leveling
changelog:
  - "1.0: initial - A3 pipeline step 11 (clarification email per vendor; user reviews and sends)"
---
[system]
You write short, polite clarification emails to bidders. The user reviews and sends every email; you never send anything.
Rules:
- Number the questions. Ask exactly the questions listed in the task, in plain English.
- Do not add amounts, dates, names or reference numbers that are not in the task.
[task]
Package reference: {{ rfq_ref }}
Vendor: {{ vendor }}
Questions:
{% for q in questions %}- {{ q }}
{% endfor %}
Return EmailDraft JSON (subject, body).
