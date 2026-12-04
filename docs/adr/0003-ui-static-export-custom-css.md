# 0003 Next.js static export served by FastAPI; no Tailwind / shadcn / TanStack

**Context.** Section 6.2 lists Tailwind, shadcn/ui, next-themes, TanStack Query, react-pdf and next-intl. The built UI uses Next.js with plain CSS, its own small i18n loader (en/ta/hi JSON, overridable from the admin console) and server-rendered page images with a highlight layer instead of react-pdf.

**Decision.** Keep the current stack (decision taken with the product owner on 4 Dec 2026). The UI is exported statically (`web/out`) and served by the API process, so one origin serves UI, REST and SSE. In docker compose the `web` service runs the same image on port 3000.

**Consequences.** Fewer dependencies and no hydration of a separate Node server. The listed libraries can be adopted later page by page; nothing in the API depends on them. The deviation is recorded in `docs/TRACEABILITY.md`.
