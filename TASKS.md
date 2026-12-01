# MVP Task Board

Use this file as the single source of truth for implementation progress.
Mark tasks only after testing.

## Day 1 --- Foundation

-   [x] D1-01 Create Git repository and frontend/backend skeleton.
    -   Acceptance: both apps start locally; README contains commands.
-   [x] D1-02 Configure Supabase project, Auth and private Storage.
    -   Acceptance: test user can sign up/sign in.
-   [x] D1-03 Implement frontend auth flow.
    -   Acceptance: protected route redirects unauthenticated user.
-   [x] D1-04 Implement FastAPI health endpoint and token verification.
    -   Acceptance: valid token accepted; invalid token rejected.
-   [x] D1-05 Create dashboard shell and API client.
    -   Acceptance: frontend displays backend health response.

## Day 2 --- Project and files

-   [x] D2-01 Create database tables and RLS policies.
    -   Acceptance: two test users cannot read each other's projects.
-   [x] D2-02 Implement Project CRUD.
    -   Acceptance: create and retrieve owned Project.
-   [x] D2-03 Implement group member/time-range form.
    -   Acceptance: validate start \< end and flag overlaps.
-   [x] D2-04 Implement private file upload.
    -   Acceptance: supported file stored; unauthorized user cannot
        fetch it.
-   [x] D2-05 Implement PDF/PPTX text extraction.
    -   Acceptance: sample files produce text with page/slide
        references.
-   [x] D2-06 Implement MP4 audio extraction.
    -   Acceptance: valid MP4 yields playable/extractable audio; invalid
        file returns safe error.

## Day 3 --- AI pipeline

-   [x] D3-01 Integrate speech-to-text.
    -   Acceptance: sample audio returns transcript and timestamps where
        provider supports them.
-   [x] D3-02 Persist transcript and extraction metadata.
    -   Acceptance: transcript can be reopened by Evaluation owner.
-   [x] D3-03 Define Pydantic report/evidence schemas.
    -   Acceptance: valid sample passes; malformed output is rejected.
-   [x] D3-04 Implement evidence extraction.
    -   Acceptance: evidence points to source/timestamp/page or is
        explicitly ungrounded/omitted.
-   [x] D3-05 Implement criterion evaluator.
    -   Acceptance: missing evidence returns NOT_EVALUATED and null
        score.
-   [x] D3-06 Implement feedback synthesis.
    -   Acceptance: duplicate issues merged; each improvement includes
        impact and recommendation.
-   [x] D3-07 Persist report and Evaluation status.
    -   Acceptance: report saved; status becomes COMPLETED or PARTIAL.

## Day 4 --- Report UI

-   [x] D4-01 Build overall feedback section.
-   [x] D4-02 Build strengths and improvement cards.
-   [x] D4-03 Build evidence/timestamp viewer.
-   [x] D4-04 Build group and individual sections where evidence
    supports attribution.
-   [x] D4-05 Display evaluated/total criteria and partial points.
-   [x] D4-06 Implement loading, empty, partial and failed states.
    -   Acceptance for D4: report page renders real API data, not
        hardcoded mock data.

## Day 5 --- Chatbot

-   [x] D5-01 Create chat session/message persistence.
-   [x] D5-02 Implement ownership-protected chat API.
-   [x] D5-03 Build evaluation context assembler.
-   [x] D5-04 Implement grounded chat prompt and response validation.
-   [x] D5-05 Build chat UI and restore previous messages.
    -   Acceptance: ask "Why this feedback?" and receive answer grounded
        in report evidence.
-   [x] D5-06 Enforce academic integrity guardrail in Chatbot.
    -   Acceptance: Chatbot politely refuses requests to do homework, write full
        presentations, or rewrite entire scripts; offers pedagogical guidance,
        structural feedback, and short sentence-level examples instead.

## Day 6 --- Integration and security

-   [x] D6-01 Build dashboard project/evaluation lists.
-   [x] D6-02 Build history and reopen report.
-   [x] D6-03 Reopen prior chat session.
-   [x] D6-04 Verify API ownership checks for every resource.
-   [x] D6-05 Verify Storage private access and RLS.
-   [x] D6-06 Run complete user journey.
    -   Acceptance: user can create, evaluate, chat, sign out and return
        to old report.

## Rubric v2.0 Migration (11-Criteria Assessment Rubric)

-   [x] R2-01 Update rubric specification docs (`RUBRIC_SPECIFICATION.md`, `AI_EVALUATION.md`).
    -   Acceptance: docs reflect the 11 criteria across 2 sections, 5-level scale
        (`EXCELLENT`, `GOOD`, `SATISFACTORY`, `LIMITED`, `UNSATISFACTORY`),
        and `NOT_EVALUATED` rules.
-   [x] R2-02 Replace `RUBRIC_CRITERIA` and `RUBRIC_LEVELS` in `rubric_data.py` with Rubric v2.0.
    -   Acceptance: all 11 criteria include official 1-5 level descriptors,
        category (`CONTENT_AND_DESIGN` / `ORAL_AND_ENGAGEMENT`), and scope
        (`GROUP` for 1-7 & 11; `INDIVIDUAL` for 8-10).
-   [x] R2-03 Update Pydantic schemas and `rubric_version` to `v2.0`.
    -   Acceptance: `CriterionResult.level` validates the 5 new levels; new
        evaluations and reports persist `rubric_version = "v2.0"`.
-   [x] R2-04 Update AI evaluation pipeline and Chat Coach language instruction.
    -   Acceptance: pipeline injects the 11 criteria and 1-5 descriptors from
        `rubric_data.py`; `MCQ_TEST` evaluates if quiz content is found in
        slides/files else returns `NOT_EVALUATED`; `LAYOUT_VISUAL_DESIGN`
        evaluates text structure/density with visual limitation note;
        criteria 8-10 evaluate `INDIVIDUAL` when group members exist; Chat
        Coach defaults to English and replies in Vietnamese when requested.
-   [x] R2-05 Update frontend rubric display (`client.ts`, `EvaluationReport.tsx`).
    -   Acceptance: Rubric Breakdown displays full criterion names grouped by
        Section I & II and formats the new 5-level labels.
-   [x] R2-06 Update and run backend tests and frontend build.
    -   Acceptance: `pytest` passes all unit/integration tests for Rubric
        v2.0 and `npm run build` succeeds without TypeScript errors.

## Video Keyframe Analysis & Non-Verbal Engagement (Post-MVP)

-   [x] V2-01 Update scope and rubric for observable non-verbal engagement (`AGENTS.md`, `AI_EVALUATION.md`, `RUBRIC_SPECIFICATION.md`, `rubric_data.py`).
    -   Acceptance: `AUDIENCE_ENGAGEMENT` (criterion 8) covers observable
        gestures, eye contact, and posture from sampled video keyframes;
        face recognition and emotion/personality inference remain prohibited.
-   [x] V2-02 Implement FFmpeg keyframe extraction with timestamps (`media_extractor.py`).
    -   Acceptance: MP4 yields bounded, compressed JPEG keyframes with
        timestamps; invalid/audio-only files are handled safely.
-   [x] V2-03 Extend AI evaluation pipeline for multimodal video frames (`pipeline.py`, `evaluation_service.py`).
    -   Acceptance: Gemini and OpenAI vision payloads include sampled
        keyframes + timestamps; audio-only or slide-only screen recordings
        without a visible presenter do not fabricate visual feedback.
-   [x] V2-04 Map keyframes to `project_members` time ranges for `INDIVIDUAL` scoring.
    -   Acceptance: group presentations attribute visual observations to the
        matching member time range when unambiguous.
-   [x] V2-05 Update Chat Coach context and frontend display for visual evidence.
    -   Acceptance: Chat Coach answers questions about eye contact/gestures
        grounded in report evidence and timestamps.
-   [x] V2-06 Add unit tests for keyframe extraction and multimodal fallback.
    -   Acceptance: `pytest` passes all tests including keyframe extraction
        and audio-only/screen-recording fallback.

## Large Video Support on Free Tier (Browser Compression & Streaming)

-   [x] L2-01 Install `@ffmpeg/ffmpeg` & `@ffmpeg/util` and create `videoCompressor.ts`.
    -   Acceptance: videos <= 48MB pass through untouched; videos > 48MB
        compress in-browser to <= 50MB MP4 with progress callback; TypeScript
        build passes.
-   [x] L2-02 Integrate browser compression and progress UI into `ProjectDetail.tsx`.
    -   Acceptance: shows compression progress (`%`) before upload, validates
        raw input <= 500MB and compressed output <= 50MB.
-   [x] L2-03 Switch backend video download and FFmpeg extraction to disk streaming.
    -   Acceptance: `evaluation_service.py` streams video to a single temp
        file on disk; `media_extractor.py` extracts audio and keyframes from
        file `Path` without loading full MP4 into RAM.
-   [x] L2-04 Add tests for disk-based streaming extraction and run full verification.
    -   Acceptance: `pytest` and `npm run build` pass.

## Day 7 --- Deployment

-   [ ] D7-01 Deploy FastAPI backend.
-   [ ] D7-02 Deploy frontend.
-   [ ] D7-03 Configure environment variables, CORS and auth redirects.
-   [ ] D7-04 Verify FFmpeg and provider credentials in deployed
    runtime.
-   [ ] D7-05 Run deployed end-to-end tests.
-   [ ] D7-06 Fix critical bugs and write demo instructions.
    -   Acceptance: external tester completes one Evaluation from upload
        to chat.

## Definition of done for every task

-   Code follows existing architecture.
-   Relevant tests pass.
-   No secrets committed.
-   Error paths are handled.
-   Documentation updated when behavior/API/schema changes.
-   No unrelated scope added.
