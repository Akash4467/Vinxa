# CLAUDE.md — Strict Engineering Rules for Vinxa Device

These rules are mandatory for every implementation, modification, refactoring and debugging task in this repository.

## 1. Engineering Principles

- Follow SOLID principles wherever they genuinely improve maintainability.
- Follow object-oriented programming (OOP) for domain logic and components with clear responsibilities.
- Use encapsulation, abstraction, inheritance and polymorphism appropriately.
- Prefer composition over unnecessary inheritance.
- Follow DRY (Don't Repeat Yourself).
- Follow KISS (Keep It Simple, Stupid).
- Follow YAGNI (You Aren't Gonna Need It).
- Apply separation of concerns.
- Maintain high cohesion and low coupling.
- Use dependency injection where it improves testability and modularity.
- Use clear interfaces and contracts between modules.
- Avoid tightly coupled components.

Do not apply design patterns just to demonstrate knowledge of design patterns. Use them only when they solve an actual engineering problem.

## 2. Code Quality and Conciseness

- Write concise, readable and maintainable code.
- Prefer the simplest correct implementation.
- Do not write excessive code for simple functionality.
- Avoid unnecessary classes, methods, abstractions and wrapper functions.
- Avoid deeply nested conditions.
- Avoid large functions that perform multiple unrelated operations.
- Avoid duplicated business logic.
- Avoid unnecessary comments that simply repeat what the code does.
- Use descriptive variable, class and function names.
- Use type hints and proper return types.
- Use early returns where they improve readability.
- Keep functions focused on one responsibility.
- Use standard library functionality before introducing additional dependencies.
- Optimize for readability first and performance where measurements justify it.

Never sacrifice correctness or maintainability merely to reduce line count.

## 3. Architecture Discipline

- Follow the established project architecture.
- Keep the application modular and independently testable.
- Separate business logic from API routes, database operations and UI components.
- Keep AI/ML model implementations behind well-defined interfaces.
- Ensure audio ingestion is independent of the physical hardware.
- Do not introduce new architectural layers without a concrete requirement.
- Do not introduce microservices, message brokers or distributed infrastructure without demonstrated need.
- Avoid circular dependencies.
- Keep shared schemas and communication contracts consistent.
- Prefer explicit dependencies over hidden global state.

Before modifying architecture, explain why the modification is necessary.

## 4. Testing Is Mandatory

Never consider a feature complete simply because the code executes.

For every meaningful implementation:

1. Identify the expected behaviour.
2. Write or update relevant test cases.
3. Implement the functionality.
4. Run the tests.
5. Fix failures.
6. Run regression tests.
7. Report the actual test results.

Testing requirements:

- Unit tests for individual functions and classes.
- Integration tests for interactions between modules.
- API tests for backend endpoints.
- WebSocket tests for real-time communication.
- Database tests for persistence and migrations.
- Frontend tests for critical user interactions.
- Regression tests for previously implemented functionality.

Test edge cases, invalid inputs, empty values, connection failures and unexpected states.

Do not:
- Skip tests to save time.
- Delete failing tests to make the suite pass.
- Modify expected results just to hide implementation bugs.
- Mock the functionality that the test is supposed to validate.
- Claim tests passed without actually executing them.

If a test cannot be executed, explicitly state why.

## 5. Incremental Development

- Work in small, independently verifiable steps.
- Complete one logical feature before starting unrelated work.
- Avoid modifying many unrelated files in a single change.
- Do not generate the entire application in one massive implementation.
- Validate each phase before moving to the next.
- Preserve existing working functionality.
- Inspect existing code before creating replacements.
- Reuse existing implementations when they are correct.

After each major task, provide:
- What was implemented.
- Files created or modified.
- Tests executed.
- Test results.
- Known limitations.
- Next recommended task.

## 6. Performance and Optimization

- Avoid premature optimization.
- Identify actual performance bottlenecks before optimizing.
- Avoid unnecessary database queries.
- Use database indexes where query patterns justify them.
- Avoid loading entire audio recordings into memory when streaming or chunked processing is appropriate.
- Use asynchronous processing for I/O-bound operations.
- Use background jobs for expensive post-recording tasks.
- Avoid blocking the FastAPI event loop with long-running inference.
- Use efficient audio buffering and chunk management.
- Avoid unnecessary frontend re-renders.
- Clean up resources, file handles, database sessions and WebSocket connections.

Never introduce caching, concurrency or complex optimization without understanding the correctness implications.

## 7. Error Handling and Reliability

- Handle errors explicitly.
- Never silently swallow exceptions.
- Do not use broad exception handling unless there is a clear recovery strategy.
- Provide meaningful error messages.
- Use structured logging.
- Validate all external inputs.
- Handle missing files, corrupted audio and invalid model configurations.
- Handle WebSocket disconnections and reconnections.
- Ensure duplicate events do not create duplicate transcript records.
- Use transactions for related database operations.
- Make retryable operations safe to retry.
- Never expose internal stack traces or secrets to users.

## 8. Database Discipline

- Use proper relational database design.
- Define foreign keys and constraints.
- Use database migrations for schema changes.
- Avoid duplicate data.
- Use transactions when multiple operations must succeed together.
- Avoid N+1 query problems.
- Never store sensitive credentials in source code.
- Do not silently delete existing data during migrations.
- Preserve transcript history and original audio references.
- Treat PostgreSQL as the source of truth for persisted meeting data.

## 9. AI/ML Engineering Rules

- Keep model inference separate from business logic.
- Use configurable model paths and settings.
- Never hardcode model-specific behaviour across the application.
- Validate model outputs before storing or displaying them.
- Never fabricate confidence scores or evaluation metrics.
- Preserve original ASR output.
- Keep normalized transcripts separate from verbatim transcripts.
- Do not let an LLM invent missing words, speakers, owners or deadlines.
- Ground meeting summaries and action items in the actual transcript.
- Make expensive inference configurable and observable.
- Document model requirements, resource usage and licensing.

## 10. Open-Source and Dependency Policy

- Prefer established open-source libraries.
- Check the license of every new dependency.
- Check model-weight licenses independently from framework licenses.
- Avoid paid APIs and proprietary runtime dependencies.
- Do not add a library for functionality that can be implemented simply using existing dependencies.
- Pin dependency versions.
- Update THIRD_PARTY_LICENSES.md when adding or replacing dependencies.
- Document any gated model download or attribution requirement.

## 11. Frontend Engineering Rules

- Use reusable React components where reuse is meaningful.
- Keep UI components separate from API communication and business logic.
- Avoid unnecessary global state.
- Use TypeScript types instead of `any` wherever possible.
- Handle loading, error, empty and success states.
- Ensure the live transcript updates without page refreshes.
- Persist data through backend APIs, never frontend-only state.
- Prevent duplicate transcript rendering.
- Keep the UI responsive and accessible.
- Avoid excessive animations and unnecessary visual complexity.

## 12. Security and Privacy

- Never commit secrets, API keys or passwords.
- Use environment variables for configuration.
- Validate file uploads.
- Restrict file access.
- Authenticate device connections.
- Validate WebSocket messages.
- Protect against SQL injection and unsafe file paths.
- Provide explicit recording and deletion controls.
- Never expose private audio through public URLs.

## 13. Git and Change Management

- Inspect Git status before making changes.
- Do not overwrite unrelated user changes.
- Do not delete existing files without justification.
- Keep changes focused and logically grouped.
- Use meaningful commit messages if asked to commit.
- Never force-push or rewrite Git history without explicit permission.
- Do not commit generated model files, recordings, credentials or large datasets.

## 14. Strict Execution Workflow

For every task, follow this sequence:

STEP 1 — UNDERSTAND
Inspect the relevant code, dependencies and existing implementation.

STEP 2 — PLAN
Identify the smallest correct solution and the files that need modification.

STEP 3 — IMPLEMENT
Write concise, modular and maintainable code.

STEP 4 — VALIDATE
Run relevant tests, type checks, linting and integration checks.

STEP 5 — REVIEW
Check for duplicated logic, unnecessary complexity, security issues and regressions.

STEP 6 — REPORT
Summarize changes and actual validation results.

Do not skip these steps.

## 15. Non-Negotiable Rules

1. Working functionality is more important than generating large amounts of code.
2. Correctness is more important than cleverness.
3. Simplicity is preferred over unnecessary abstraction.
4. Tests are mandatory for meaningful changes.
5. Existing working features must not break.
6. No fake implementations presented as completed features.
7. No fabricated test results or performance claims.
8. No unnecessary dependencies or architectural complexity.
9. No paid APIs or proprietary dependencies without explicit approval.
10. Do not make unrelated changes while implementing a requested feature.
11. Ask before making destructive changes or changing major architectural decisions.
12. If a requirement is ambiguous, clarify it rather than inventing behaviour.

**Final principle: Think carefully, design simply, implement minimally, test thoroughly and document accurately.**