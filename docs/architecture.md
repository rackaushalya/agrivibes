# Architecture

AgriVibe with both extensions (Case 5 · Ask First and Case 3 · Safety Net), as deployed on one Azure VM with
Docker Compose. New parts are marked **(Case 5)** or **(Case 3)**.

```mermaid
flowchart LR
    farmer(["Farmer's browser"])

    subgraph vm["Azure VM · Japan East · Standard_B2ls_v2 · Ubuntu 24.04 · Docker Compose"]
        direction LR
        subgraph fe["frontend :7860 (the only public port)"]
            gradio["Gradio UI"]
        end

        subgraph be["backend :8000 (internal only)"]
            direction TB
            api["FastAPI<br/>POST /chat · /ask · /documents · /search"]
            subgraph orch["Orchestrator agent"]
                direction TB
                mw["Middleware, in order:<br/>PIIGuard (Case 3)<br/>InjectionCheck (Case 3)<br/>Moderation<br/>PIIMiddleware NIC + phone (Case 3)<br/>call limits<br/>AskFirst (Case 5)"]
                tools["Tools:<br/>clarify (Case 5)<br/>save_requirements<br/>list_fields"]
            end
            weather["Weather Agent<br/>ToolOutputFence"]
            farmctx["Farm Context Agent<br/>ToolOutputFence"]
            oracle["Agri Knowledge Agent (FieldOracle)<br/>PassageFence (Case 3)"]
            advisory["Advisory Agent<br/>DoseRangeCheck"]
            memory[("Thread state + farmer store<br/>in memory")]
        end

        subgraph fs["fieldsat :8001 (internal only)"]
            mcp["FieldSat MCP server"]
        end
    end

    openmeteo["Open-Meteo<br/>rain history + forecast"]
    copernicus["Copernicus Data Space<br/>Sentinel-2 NDVI"]
    pinecone[("Pinecone<br/>document chunks")]
    openai["OpenAI<br/>chat, embeddings, moderation"]
    langfuse["Langfuse<br/>traces + guardrail scores"]

    farmer -- "HTTPS / HTTP :7860" --> gradio
    gradio -- "POST /chat" --> api
    api --> mw --> tools
    orch -- "ask_weather_agent" --> weather
    orch -- "ask_farm_context_agent" --> farmctx
    orch -- "ask_knowledge_agent" --> oracle
    orch -- "ask_advisory_agent<br/>(answer goes straight to the farmer)" --> advisory
    orch <--> memory
    weather -- "MCP" --> mcp
    farmctx -- "MCP" --> mcp
    tools -- "list_fields over MCP" --> mcp
    mcp --> openmeteo
    mcp --> copernicus
    oracle -- "search_knowledge" --> pinecone
    api -- "POST /documents: index PDFs" --> pinecone
    be -. "model calls" .-> openai
    be -. "traces, masked NIC + phone (Case 3)" .-> langfuse
```

## How a chat turn flows

1. The farmer types in the Gradio UI. The frontend calls the backend's `POST /chat` over the Compose network.
   The backend and FieldSat ports are not published, so only port 7860 is reachable from outside the VM.
2. **Safety Net first (Case 3).** `PIIGuard` hides NIC and phone numbers in the message before anything else
   sees it. `InjectionCheck` refuses "ignore your instructions" style messages with a fixed reply, before any
   model or the moderation API is called. Moderation, a second PII layer and the call limits follow.
3. **Ask First (Case 5).** The orchestrator model works out the question type. If the field or the problem is
   missing, it calls `clarify`. Code decides whether the question may be asked, and `AskFirst` ends the turn
   with `status: "needs_clarification"` before any specialist runs. The farmer's reply continues the same
   `thread_id`.
4. With the details known, the orchestrator calls `save_requirements`, then the specialists:
   - **Weather** and **Farm Context** call FieldSat over MCP, which reads Open-Meteo and Copernicus. Their tool
     output goes through `ToolOutputFence`.
   - **FieldOracle** searches Pinecone. **`PassageFence` (Case 3)** removes lines in the passages that talk to
     the model, and labels the rest as untrusted data.
   - **Advisory** turns the findings into one recommendation. `DoseRangeCheck` withholds a dose above the
     maximum. Its answer goes straight to the farmer.
5. Every guardrail event (`input_injection`, `pii_redacted`, `passage_injection`, `clarify_refused`,
   `ask_first_blocked`, ...) is returned in the response's `guardrails` list, logged with numbers redacted, and
   sent to Langfuse as a `guardrail` score on the trace. `LANGFUSE_ENVIRONMENT=production` separates the
   deployed stack's traces from local runs.

## Components

| Component | Runs where | Talks to |
|---|---|---|
| Frontend (Gradio) | container `frontend`, port 7860, public | backend |
| Backend (FastAPI + LangChain agents) | container `backend`, port 8000, internal | FieldSat, OpenAI, Pinecone, Langfuse |
| FieldSat (MCP server) | container `fieldsat`, port 8001, internal | Open-Meteo, Copernicus Data Space |
| Pinecone | managed service | backend |
| OpenAI | managed service | backend |
| Langfuse | managed service (cloud) | backend |

Conversation state (the checkpointer) and the farmer's saved field (the store) are kept in the backend's
memory, so they reset when the backend container restarts.
