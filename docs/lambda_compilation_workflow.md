# CE Router Compilation Workflow and Architecture

## Overview

Compiler Explorer has implemented a **CE Router-based compilation endpoint system** with **hybrid routing architecture** that intelligently routes compilation requests based on environment-specific strategies. This system replaces direct ALB-to-instance routing for compilation endpoints, enabling better scalability, reliability, and workload distribution.

The new architecture supports two routing strategies:
- **Queue-based routing**: For prod, staging, beta, winprod, winstaging, wintest and gpu, using SQS queues with WebSocket result delivery
- **Direct URL forwarding**: For specialized environments (aarch64prod, aarch64staging, profileprod, profilestaging, runner) that forward requests directly to environment URLs

Unlike the traditional model where compilation requests hit instances directly, the CE Router system creates a **smart routing layer** that uses a DynamoDB routing table with environment-isolated composite keys to make routing decisions, preventing cross-environment conflicts while supporting diverse deployment architectures.

This document describes the complete workflow, hybrid routing architecture, and operational model for CE Router-based compilation in Compiler Explorer.

## Hybrid Routing Architecture Flow

### Queue-Based Routing (Most Environments)

```mermaid
sequenceDiagram
    participant User
    participant ALB as Application Load Balancer
    participant Router as CE Router
    participant DDB as DynamoDB<br/>CompilerRouting
    participant SQS as SQS FIFO Queue<br/>compilation-queue
    participant WS as WebSocket API<br/>Events System
    participant Instance as Compiler Instance<br/>(Backend Worker)

    User->>ALB: 1. POST /api/compiler/gcc/compile
    ALB->>Router: 2. Route to compilation endpoint
    Router->>Router: 3. Parse request & generate GUID
    Router->>DDB: 4. Lookup routing: prod#gcc
    DDB->>Router: 5. Return: {type: "queue", target: "prod-compilation-queue"}
    Router->>WS: 6. Subscribe to GUID for results, and wait for the ack
    Router->>SQS: 7. Queue compilation request<br/>{guid, compilerid, source, options}

    Instance->>SQS: 8. Poll for compilation work
    SQS->>Instance: 9. Return compilation message
    Instance->>Instance: 10. Execute compilation
    Instance->>WS: 11. Send results with GUID
    WS->>Router: 12. Route results to subscriber
    Router->>ALB: 13. Return compilation response
    ALB->>User: 14. Display compilation output
```

### Direct URL Forwarding (environments that take no queued work)

```mermaid
sequenceDiagram
    participant User
    participant ALB as Application Load Balancer
    participant Router as CE Router
    participant DDB as DynamoDB<br/>CompilerRouting
    participant ENV as Environment URL<br/>godbolt.org/aarch64prod

    User->>ALB: 1. POST /api/compiler/remote-compiler/compile
    ALB->>Router: 2. Route to compilation endpoint
    Router->>Router: 3. Parse request (no GUID needed)
    Router->>DDB: 4. Lookup routing: prod#remote-compiler
    DDB->>Router: 5. Return: {type: "url", target: "https://godbolt.org/aarch64prod/api/compiler/remote-compiler/compile"}
    Router->>ENV: 6. Forward request directly
    ENV->>Router: 7. Return compilation response
    Router->>ALB: 8. Return response with CORS headers
    ALB->>User: 9. Display compilation output

    Note over Router,ENV: No WebSocket or SQS involved<br/>Direct HTTP forwarding for performance
```

### Key Interactions Explained

#### Queue-Based Routing Flow:
1. **User → ALB**: User submits code for compilation via standard REST API
2. **ALB → CE Router**: Load balancer routes compilation requests to CE Router service
3. **CE Router → DynamoDB**: Looks up routing strategy using environment-prefixed composite key (e.g., `prod#gcc`)
4. **DynamoDB → CE Router**: Returns routing decision: `{type: "queue", target: "prod-compilation-queue"}`. The router adds the active color to get the queue, such as `prod-compilation-queue-blue.fifo`. If its compilation cache already holds the result, it answers now without queueing
5. **CE Router → WebSocket**: Subscribes to unique GUID to receive compilation results and waits for the acknowledgement (BEFORE sending to SQS)
6. **CE Router → SQS**: Queues compilation request with GUID and all necessary context
7. **Instance → SQS**: Backend instances poll queue for compilation work
8. **Instance → Local**: Executes compilation using existing compiler infrastructure
9. **Instance → WebSocket**: Sends compilation results with GUID
10. **WebSocket → CE Router**: Routes results back to waiting CE Router service
11. **CE Router → User**: Returns compilation output in expected format

#### Direct URL Forwarding Flow:
1. **User → ALB**: User submits code for compilation via standard REST API
2. **ALB → CE Router**: Load balancer routes compilation requests to CE Router service
3. **CE Router → DynamoDB**: Looks up routing strategy using environment-prefixed composite key (e.g., `prod#remote-compiler`)
4. **DynamoDB → CE Router**: Returns routing decision: `{type: "url", target: "https://godbolt.org/aarch64prod/api/compiler/remote-compiler/compile"}`
5. **CE Router → Environment URL**: Forwards request directly to target environment with original headers and body
6. **Environment URL → CE Router**: Returns compilation response (success or error)
7. **CE Router → User**: Returns response with appropriate CORS headers and formatting

## Routing Decision System

### DynamoDB CompilerRouting Table

The CE Router uses a DynamoDB table to determine how to route each compilation request. This table provides environment isolation and supports hybrid routing strategies.

**Table Structure:**
- **Primary Key**: `compilerId` (composite key format: `environment#compiler_id`)
- **Attributes**: `queueName`, `queueEnvironment`, `environment`, `routingType`, `targetUrl`, `lastUpdated`

**Composite Key Benefits:**
- **Environment Isolation**: Prevents cross-environment routing conflicts
- **Multi-Environment Support**: Single table serves all environments (prod, staging, beta, winprod, etc.)

**Example Entries:**

| compilerId | queueName | queueEnvironment | environment | routingType | targetUrl |
|------------|-----------|------------------|-------------|-------------|-----------|
| `prod#gcc-trunk` | `prod-compilation-queue` | `` | `prod` | `queue` | `` |
| `prod#vcpp_v19_51_VS18_6_x64` | `winprod-compilation-queue` | `winprod` | `prod` | `queue` | `` |
| `prod#nvcc-12` | `gpu-compilation-queue` | `gpu` | `prod` | `queue` | `` |
| `prod#remote-compiler` | `` | `` | `prod` | `url` | `https://godbolt.org/aarch64prod/api/compiler/remote-compiler/compile` |

### Environment Routing Strategies

The system supports different routing strategies based on environment characteristics:

**Queue Environments** (SQS + WebSocket):
- `prod`, `staging`, `beta` → Standard compilation queue routing
- `winprod`, `winstaging`, `wintest`, `gpu` → Their own compilation queues. A remote compiler's row names the queue's
  environment in `queueEnvironment`, so the router uses that environment's active colour, not its own

**URL Environments** (Direct HTTP forwarding):
- `aarch64prod`, `aarch64staging` → ARM64-specific direct forwarding
- `profileprod`, `profilestaging` → Benchmark execution hosts
- `runner` → CI/testing environment forwarding

**Routing Decision Logic:**
```
if (routingType === "url") {
    // Direct URL forwarding - no WebSocket/SQS needed
    forward_to_environment_url(targetUrl)
} else {
    // Queue-based routing - use WebSocket for results
    subscribe_to_websocket(guid)  // waits for the ack
    send_to_sqs_queue(queueName, compilation_request)
    wait_for_websocket_result(guid)
}
```

### Environment Context in CE Router

Each CE Router deployment includes `ENVIRONMENT_NAME` to provide routing context:
- **Environment Variable**: `ENVIRONMENT_NAME=prod|staging|beta`, set by the router itself from `--env` or `ENVIRONMENT`
- **Composite Key Construction**: `${ENVIRONMENT_NAME}#${compiler_id}`
- **Fallback Strategy**: If the composite key is not found, or DynamoDB fails, use the router's own environment's queue

## Architecture Comparison

### Traditional Direct-Route Model

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     Traditional Direct Routing                          │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  [User Request] → [ALB] → [Instance] → [Compilation] → [Results]        │
│                     │         │             │                           │
│                     ↓         ↓             ↓                           │
│                [Direct]   [Immediate]   [Synchronous]                   │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### Hybrid CE Router Routing Model

```
┌─────────────────────────────────────────────────────────────────────────┐
│                      Hybrid CE Router Routing Architecture              │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│ ┌─────────────────────┐     ┌─────────────────────┐                     │
│ │   CE Router Layer   │     │   DynamoDB Table    │                     │
│ │  (Smart Router)     │────►│  CompilerRouting    │                     │
│ ├─────────────────────┤     ├─────────────────────┤                     │
│ │ • Request Parsing   │     │ • Composite Keys    │                     │
│ │ • Environment Lookup│     │ • Environment Isolation                   │
│ │ • Routing Decision  │     │ • Hybrid Strategies │                     │
│ │ • Response Handling │     │                     │                     │
│ └─────────────┬───────┘     └─────────────────────┘                     │
│               │                                                         │
│               ▼                                                         │
│ ┌─────────────────────────────────────────────────────────────────────┐ │
│ │                    ROUTING DECISION                                 │ │
│ └─────────────┬───────────────────────────────────┬───────────────────┘ │
│               │                                   │                     │
│               ▼                                   ▼                     │
│ ┌─────────────────────┐                 ┌─────────────────────┐         │
│ │   Queue Routing     │                 │   URL Routing       │         │
│ │  (prod, staging,    │                 │  (aarch64*,         │         │
│ │   beta, win*, gpu)  │                 │   profile*)         │         │
│ ├─────────────────────┤                 ├─────────────────────┤         │
│ │ • WebSocket Setup   │                 │ • Direct Forward    │         │
│ │ • SQS Queue Send    │                 │ • HTTP Proxy        │         │
│ │ • Result Waiting    │                 │ • CORS Headers      │         │
│ │ • Backend Workers   │                 │ • Error Passthrough │         │
│ └─────────────────────┘                 └─────────────────────┘         │
│           │                                           │                 │
│           ▼                                           ▼                 │
│ ┌─────────────────────┐                 ┌─────────────────────┐         │
│ │   SQS FIFO Queue    │                 │  Environment URLs   │         │
│ │ {env}-compilation-  │                 │ godbolt.org/        │         │
│ │   queue-{color}     │                 │   aarch64prod       │         │
│ └─────────────────────┘                 └─────────────────────┘         │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

## Detailed Component Interactions

```mermaid
graph TB
    subgraph router [CE Router Layer]
        LF[CE Router<br/>Smart Router]
    end

    subgraph routing [Routing Infrastructure]
        RT[DynamoDB<br/>CompilerRouting]
    end

    subgraph queue_path [Queue-Based Path]
        SQS[SQS FIFO Queue<br/>compilation-queue]
        WS[WebSocket API<br/>Results Channel]
        CI[Queue Consumer<br/>Backend Instances]
    end

    subgraph url_path [URL-Based Path]
        ENV[Environment URLs<br/>godbolt.org/aarch64prod]
    end

    subgraph infra [Supporting Infrastructure]
        ALB[Application<br/>Load Balancer]
        S3[S3 Storage]
        LOG[Papertrail<br/>Logs]
    end

    %% Main flow
    ALB -->|1. Route request| LF
    LF -->|2. Lookup routing| RT
    RT -->|3. Return strategy| LF

    %% Queue routing path
    LF -->|4a. Queue route| WS
    LF -->|5a. Send message| SQS
    CI -->|6a. Poll work| SQS
    CI -->|7a. Execute| CI
    CI -->|8a. Send results| WS
    WS -->|9a. Route to subscriber| LF

    %% URL routing path
    LF -->|4b. URL route| ENV
    ENV -->|5b. Return response| LF

    %% Response
    LF -->|6. Return response| ALB

    %% Supporting connections
    LF -.->|Logs| LOG
    CI -.->|Logs| LOG
    LF <-.->|Large messages, results and jobs| S3

    classDef router fill:#fff3e0,stroke:#ff8f00,color:#000
    classDef routing fill:#f3e5f5,stroke:#7b1fa2,color:#000
    classDef queue fill:#e8f5e8,stroke:#2e7d32,color:#000
    classDef url fill:#e3f2fd,stroke:#1565c0,color:#000
    classDef infra fill:#fafafa,stroke:#424242,color:#000

    class LF router
    class RT routing
    class SQS,WS,CI queue
    class ENV url
    class ALB,S3,LOG infra
```

## Configuration Details

### CE Router Environment Variables

The CE Router only needs to be told its environment, with `--env` or `ENVIRONMENT`. The defaults for the rest are in
`src/index.ts` in the ce-router repository:

- **`ENVIRONMENT`**: `prod`, `beta` or `staging`. Used to construct composite keys for DynamoDB routing lookups (e.g., `prod#gcc-trunk`)
- **`WEBSOCKET_URL`**: Overrides the environment's WebSocket endpoint, such as `wss://events.compiler-explorer.com/prod`
- **`TIMEOUT_SECONDS`**: How long to wait for the result of an ordinary request
- **`ASYNC_TIMEOUT_SECONDS`**, **`ASYNC_MAX_WAIT_SECONDS`**: The same for a request sent with `Prefer: respond-async`, and the longest it may wait before the router answers with a 202
- **Queue URLs**: Not configured. The router builds them from the routing table and the active color
- **Routing Context**: CE Router uses environment name to determine correct routing strategy
- **Hybrid Support**: Same CE Router code supports both queue-based and URL-based routing

### ALB Listener Rules

The rules are active for prod, staging and beta. They are not in Terraform: `ce ce-router enable` creates and updates
them (`bin/lib/cli/ce_router.py`). Each environment has one rule, which forwards these paths to its CE Router target
group (staging's and beta's start with `/staging` and `/beta`):

- `/api/compiler/*/compile`
- `/api/compiler/*/cmake`
- `/api/compiler/*/build/*`
- `/api/job/*`

### Instance Queue Consumer Configuration

```properties
# etc/config/compiler-explorer.beta.properties in the compiler-explorer repository
compilequeue.queue_url=https://sqs.us-east-1.amazonaws.com/052730242331/beta-compilation-queue.fifo
compilequeue.events_url=wss://events.compiler-explorer.com/beta
```

`compiler-explorer.amazon.properties` sets `compilequeue.is_worker`, `compilequeue.worker_threads` and
`compilequeue.poll_interval_ms`. An instance started with `--instance-color` adds the color to the queue's name.

## Routing Management CLI Tools

The system includes comprehensive CLI tools for managing the compiler routing table:

### Available Commands

```bash
# Update routing table for specific environment from live API data
ce --env prod compiler-routing update --dry-run
ce --env winprod compiler-routing update --skip-confirmation

# Show current routing statistics across all environments
ce compiler-routing status

# Look up routing for specific compiler in environment context
ce --env prod compiler-routing lookup gcc-trunk
ce --env winprod compiler-routing lookup msvc-19

# Validate routing table consistency against live API
ce compiler-routing validate --env prod
ce compiler-routing validate  # validates all environments

# Clear routing entries for specific environment
ce compiler-routing clear --env staging --skip-confirmation
```

### Management Workflow

**Daily Operations:**
1. **Monitor Status**: `ce compiler-routing status` to check table health
2. **Validate Consistency**: `ce compiler-routing validate` to identify drift
3. **Update from API**: `ce --env prod compiler-routing update` after compiler deployments

**Environment Setup:**
1. **Clear Old Data**: `ce compiler-routing clear --env staging`
2. **Populate Fresh**: `ce --env staging compiler-routing update`
3. **Verify Setup**: `ce compiler-routing validate --env staging`


### Routing Table Statistics

`ce compiler-routing status` prints the current totals by environment, routing type and queue.

## Hybrid Routing Decision Visualization

```mermaid
flowchart TD
    Start([Compilation Request]) --> Parse[Parse Request<br/>Extract compiler_id]
    Parse --> Lookup[DynamoDB Lookup<br/>env#compiler_id]

    Lookup --> Found{Entry Found?}
    Found -->|No| Default[Use Own Environment's<br/>SQS Queue]
    Found -->|Yes| CheckType{routingType?}

    CheckType -->|queue| Queue[Queue-Based Routing]
    CheckType -->|url| URL[URL-Based Routing]

    Queue --> WebSocket[Setup WebSocket<br/>Subscription]
    WebSocket --> SQS[Send to SQS<br/>Queue]
    SQS --> Wait[Wait for WebSocket<br/>Result]
    Wait --> QueueResponse[Return Queue<br/>Response]

    URL --> Forward[Forward to<br/>Environment URL]
    Forward --> URLResponse[Return Direct<br/>Response]

    Default --> Queue

    classDef decision fill:#fff3e0,stroke:#f57c00,stroke-width:2px,color:#000
    classDef queue fill:#e8f5e8,stroke:#2e7d32,stroke-width:2px,color:#000
    classDef url fill:#e1f5fe,stroke:#0277bd,stroke-width:2px,color:#000
    classDef start fill:#f3e5f5,stroke:#6a1b9a,stroke-width:2px,color:#000

    class Found,CheckType decision
    class Queue,WebSocket,SQS,Wait,QueueResponse,Default queue
    class URL,Forward,URLResponse url
    class Start,Parse,Lookup start
```

## Complete Compilation Workflow

### 1. User Submits Compilation Request

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        Step 1: User Request                             │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  User compiles C++ code via standard API:                               │
│  • POST /beta/api/compiler/gcc/compile                                  │
│  • Content-Type: application/json or text/plain                         │
│  • Accept: application/json or text/plain                               │
│  • Body: {"source": "int main(){}", "options": {...}}                   │
│                                                                         │
│  Request routed by: beta's CE Router ALB listener rule                  │
│  Target: CE Router target group (ce-router-beta)                        │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2. CE Router Request Processing

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Step 2: CE Router Request Handling                   │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  CE Router service execution:                                           │
│  1. Read the HTTP request                                               │
│  2. Extract compiler ID from path: /api/compiler/{gcc}/compile          │
│  3. Parse request body (JSON or plain text)                             │
│  4. Store Accept header for response formatting                         │
│  5. Generate unique GUID for request tracking                           │
│                                                                         │
│  Request parsing logic:                                                 │
│  • JSON requests: Parse full options object                             │
│  • Plain text: Wrap as {"source": body}                                 │
│  • Headers preserved for downstream processing                          │
│                                                                         │
│  Key decision points:                                                   │
│  • Content-Type determines parsing strategy                             │
│  • Accept header determines response format                             │
│  • Path pattern extracts compiler identifier                            │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 3. WebSocket Subscription Setup

```
┌─────────────────────────────────────────────────────────────────────────┐
│                  Step 3: WebSocket Result Subscription                  │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  CE Router uses its one persistent WebSocket connection:                │
│                                                                         │
│  1. Connected to: wss://events.compiler-explorer.com/beta               │
│  2. Send subscription message:                                          │
│     subscribe-with-ack: abc123def-456-789...                            │
│  3. Wait for the ack, so that no result can be missed                   │
│  4. Start waiting for the result, up to TIMEOUT_SECONDS                 │
│                                                                         │
│  WebSocket connection management:                                       │
│  • Automatic reconnection on connection failure                         │
│  • Pings detect unresponsive connections                                │
│  • Error logging for debugging purposes                                 │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 4. SQS Message Submission

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     Step 4: SQS Queue Submission                        │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Compilation request queued:                                            │
│                                                                         │
│  Queue: beta-compilation-queue-blue.fifo (the active color)             │
│  Message structure:                                                     │
│  {                                                                      │
│    "guid": "abc123def-456-789...",                                      │
│    "compilerId": "gcc",                                                 │
│    "isCMake": false,                                                    │
│    "resultWaitMs": 60000,                                               │
│    "headers": {                                                         │
│      "Accept": "application/json",                                      │
│      "Content-Type": "application/json"                                 │
│    },                                                                   │
│    "source": "int main() { return 0; }",                                │
│    "options": ["-O2"],                                                  │
│    "filters": {},                                                       │
│    "backendOptions": {},                                                │
│    "tools": [],                                                         │
│    "libraries": [],                                                     │
│    "files": [],                                                         │
│    "executeParameters": {}                                              │
│  }                                                                      │
│                                                                         │
│  FIFO properties:                                                       │
│  • MessageGroupId and MessageDeduplicationId: the request's GUID        │
│  • Visibility timeout and retention: set in                             │
│    terraform/modules/blue_green/main.tf                                 │
│  • A message over the SQS size limit is stored in S3 instead, and the   │
│    queued message says where                                            │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 5. Instance Message Processing

```
┌─────────────────────────────────────────────────────────────────────────┐
│                   Step 5: Instance Queue Processing                     │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Compiler instance receives message:                                    │
│                                                                         │
│  1. Queue consumer long-polls SQS                                       │
│  2. Receives compilation message from queue                             │
│  3. Extract: guid, compilerId, source, options, headers                 │
│  4. Delete message from queue (prevents reprocessing)                   │
│                                                                         │
│  Compilation execution:                                                 │
│  1. Load compiler configuration for compiler_id                         │
│  2. Setup compilation environment                                       │
│  3. Execute compilation with provided source/options                    │
│  4. Capture output: stdout, stderr, exit code                           │
│  5. Apply any filters or transformations                                │
│                                                                         │
│  Standard Compiler Explorer flow:                                       │
│  • Uses existing compiler infrastructure                                │
│  • Same filtering and output processing                                 │
│  • No changes to compilation logic                                      │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 6. Result Publication via WebSocket

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Step 6: Result Publication                           │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Instance publishes compilation results:                                │
│                                                                         │
│  1. Use the open connection: wss://events.compiler-explorer.com/beta    │
│  2. Send result message (or, for a large result, its s3Key):            │
│                                                                         │
│     {                                                                   │
│       "guid": "abc123def-456-789...",                                   │
│       "code": 0,                                                        │
│       "stdout": [{"text": "#include <iostream>..."}],                   │
│       "stderr": [],                                                     │
│       "asm": [                                                          │
│         {"text": "main:", "line": 1},                                   │
│         {"text": "  push rbp", "line": 2},                              │
│         {"text": "  mov rbp, rsp", "line": 3}                           │
│       ],                                                                │
│       "compileTime": 1250,                                              │
│       "compilationOptions": ["-O2"],                                    │
│       "tools": [],                                                      │
│       "okToCache": true                                                 │
│     }                                                                   │
│                                                                         │
│  WebSocket infrastructure:                                              │
│  • AWS API Gateway + DynamoDB routing                                   │
│  • DynamoDB subscription tracking                                       │
│  • Automatic message delivery to subscribers                            │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 7. CE Router Response Processing

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Step 7: CE Router Response Handling                  │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  CE Router receives and processes results:                              │
│                                                                         │
│  1. WebSocket client receives message with matching GUID                │
│  2. Parse compilation result JSON                                       │
│  3. Apply content negotiation based on Accept header:                   │
│                                                                         │
│     Accept: application/json:                                           │
│     • Return full compilation result object                             │
│     • Include asm, stdout, stderr, metadata                             │
│     • Content-Type: application/json                                    │
│                                                                         │
│     Accept: text/plain (default):                                       │
│     • Extract assembly text from asm array                              │
│     • Return plain text assembly only                                   │
│     • Content-Type: text/plain                                          │
│                                                                         │
│  4. Return HTTP response to ALB                                         │
│                                                                         │
│  Error handling:                                                        │
│  • Timeout: Return 408 Request Timeout                                  │
│  • Subscription or queue failure: Return 500 Internal Server Error      │
│  • Compilation errors: Return 200 with error details                    │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 8. User Response and Display

```
┌─────────────────────────────────────────────────────────────────────────┐
│                       Step 8: User Response                             │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  ALB returns response to user:                                          │
│                                                                         │
│  HTTP 200 OK                                                            │
│  Content-Type: application/json                                         │
│  Content-Length: 1234                                                   │
│                                                                         │
│  {                                                                      │
│    "code": 0,                                                           │
│    "stdout": [],                                                        │
│    "stderr": [],                                                        │
│    "asm": [                                                             │
│      {"text": "main:", "line": 1},                                      │
│      {"text": "  push rbp", "line": 2},                                 │
│      {"text": "  mov rbp, rsp", "line": 3},                             │
│      {"text": "  xor eax, eax", "line": 4},                             │
│      {"text": "  pop rbp", "line": 5},                                  │
│      {"text": "  ret", "line": 6}                                       │
│    ],                                                                   │
│    "compileTime": 1250,                                                 │
│    "okToCache": true                                                    │
│  }                                                                      │
│                                                                         │
│  User experience:                                                       │
│  • Same API response format as traditional model                        │
│  • Transparent queue-based processing                                   │
│  • Enhanced reliability through async architecture                      │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

## Component Deep Dive

### CE Router Service Architecture

**Request Processing Pipeline:**

The CE Router service implements a sophisticated request handling pipeline:

1. **Request Parsing**: Express reads the path, headers, and body
2. **Compiler ID Extraction**: Takes the compiler identifier from the URL path
3. **Content Negotiation**: Supports both JSON and plain text request/response formats
4. **WebSocket Management**: Waits for the subscription to be acknowledged before queuing request
5. **Response Formatting**: Applies Accept header-based content negotiation

**Environment-Specific Configuration:**

| Environment | CE Router Instance | SQS Queues | WebSocket URL |
|-------------|-----------------|-----------|---------------|
| **Beta** | `ce-router-beta` | `beta-compilation-queue-{blue,green}.fifo` | `wss://events.compiler-explorer.com/beta` |
| **Staging** | `ce-router-staging` | `staging-compilation-queue-{blue,green}.fifo` | `wss://events.compiler-explorer.com/staging` |
| **Production** | `ce-router-prod` | `prod-compilation-queue-{blue,green}.fifo` | `wss://events.compiler-explorer.com/prod` |

### SQS Queue Architecture

**Queue Characteristics:**

- **Message Groups**: Each request is its own group (its GUID), so one stuck message does not hold up the others
- **Message Deduplication**: By GUID, so a retried send does not queue the request twice
- **Visibility Timeout and Message Retention**: Set in `terraform/modules/blue_green/main.tf`

**Message Structure Standardization:**

All compilation messages follow a consistent schema:

```json
{
  "guid": "unique-request-identifier",
  "compilerId": "extracted-from-url-path",
  "isCMake": false,
  "resultWaitMs": 60000,
  "headers": "preserved-request-headers",
  "source": "int main() { return 0; }",
  "options": ["-O2"],
  "filters": {},
  "backendOptions": {},
  "tools": [],
  "libraries": [],
  "files": [],
  "executeParameters": {}
}
```

`resultWaitMs` says how long the router waits, so a worker can drop a request that nobody is waiting for. A build request
also has a `buildSystem`, and an asynchronous one has `wantsStatus`.

### WebSocket Communication

**Bidirectional Communication Model:**

1. **CE Router → WebSocket**: Subscribes to GUID, waits for results
2. **Instance → WebSocket**: Publishes compilation results with GUID
3. **WebSocket → CE Router**: Routes results to appropriate subscribers

**Connection Management:**

- **One Connection**: Each router keeps a single connection open for all its requests
- **Automatic Reconnection**: At once, then at a fixed interval, resubscribing to the requests still waiting
- **Timeout Handling**: `TIMEOUT_SECONDS` for compilation results
- **Subscription Cleanup**: Unsubscribes after result delivery

### Content Negotiation System

**Request Format Handling:**

| Content-Type | Processing Strategy |
|--------------|-------------------|
| `application/json` | Parse as JSON object |
| `text/plain` | Wrap as `{"source": body}` |
| *Missing/Other* | Treat as plain text |

**Response Format Selection:**

| Accept Header | Response Format |
|---------------|-----------------|
| `application/json` | Full compilation result object |
| `text/plain` | Assembly text only |
| *Missing/Other* | Default to plain text |

## Emergency Management CLI Commands

The system includes emergency functionality to immediately disable CE Router routing and fall back to instance-based routing:

### Available Commands

```bash
# Disable CE Router ALB routing for an environment
ce ce-router disable -e beta
ce ce-router disable -e prod --skip-confirmation

# Re-enable CE Router ALB routing after emergency
ce ce-router enable -e beta
ce ce-router enable -e prod --skip-confirmation

# Check current ALB routing status (not Terraform config)
ce ce-router status        # Shows all environments
```

### Emergency Operation

The disable command modifies ALB listener rules directly (bypassing Terraform) for immediate effect:

1. **Disable**: Changes path pattern to `/killswitch-disabled-{env}-*` (never matches)
2. **Enable**: Restores original path patterns (`/api/compiler/*/compile`, `/api/compiler/*/cmake`, `/api/compiler/*/build/*`, `/api/job/*`). Run it again after the patterns change in code: it updates an enabled rule whose patterns are out of date
3. **Status**: Shows actual ALB rule state with indicators:
   - 🟢 ACTIVE: CE Router routing active
   - 🔴 DISABLED: Using instance routing
   - 🟡 UNKNOWN: The rule's path patterns aren't recognised

### Emergency Response Workflow

```bash
# 1. Detect CE Router compilation issues
# 2. Disable CE Router for affected environment
ce ce-router disable -e prod

# 3. Traffic immediately falls back to instance routing
# 4. Investigate and fix CE Router issues
# 5. Re-enable when resolved
ce ce-router enable -e prod

# 6. Verify status
ce ce-router status
```

### Important Notes

- Changes take effect **immediately** without deployment
- Bypasses Terraform configuration (manual ALB rule modification)
- Works independently of blue-green deployments
- No impact on other environments when targeting specific environment

## Operational Characteristics

### Performance Benefits

**Improved Scalability:**

- **Request Buffering**: CE Router handles traffic spikes through queue buffering
- **Worker Isolation**: Compilation instances focus solely on compilation work
- **Horizontal Scaling**: Independent scaling of request handling and compilation
- **Load Distribution**: Even workload distribution across available instances

**Enhanced Reliability:**

- **Fault Tolerance**: Requests still in the queue survive instance failures
- **Graceful Degradation**: Timeout handling prevents indefinite hangs
- **Isolation Benefits**: Request processing isolated from compilation environment

### Deployment Strategy

The CE Router serves prod, staging and beta:

- **ALB Listener Rules**: Easily toggled for traffic routing
- **Blue-Green Compatible**: Works with existing blue-green deployment model
- **Rollback Capability**: Simple rule disabling reverts to direct routing

### Monitoring and Observability

**CloudWatch Metrics:**

- **CE Router Metrics**: Request count, processing time, error rate, timeout rate
- **SQS Metrics**: Message count, age of oldest message, receive count
- **WebSocket Metrics**: Connection count, message delivery success rate

**Log Aggregation:**

- **CE Router Logs**: Sent to Papertrail as `router.<environment>`
- **Instance Logs**: Queue polling, compilation execution, result publishing
- **WebSocket Logs**: Connection lifecycle, message routing, subscription management

## Error Handling and Edge Cases

### Failure Scenarios

**CE Router Service Failures:**

1. **Timeout During Compilation**: Return 408 Request Timeout with descriptive message
2. **WebSocket Connection Failure**: Reconnect automatically. A request that cannot subscribe in time gets a 500 error
3. **SQS Queue Failure**: Return 500 Internal Server Error
4. **URL Forwarding Failure**: Return 502 Bad Gateway

**Queue Processing Failures:**

1. **Message Parsing Errors**: Log error, delete message, send error result via WebSocket
2. **Compiler Not Found**: Return compilation error with appropriate message
3. **Compilation Timeout**: Kill process, return timeout error via WebSocket
4. **WebSocket Publishing Failure**: Resend a limited number of times, stopping once acknowledged or once the router has stopped waiting

**Network and Infrastructure Failures:**

1. **WebSocket Infrastructure Outage**: Requests fail with a 500 or time out
2. **SQS Service Degradation**: Request queuing delays, eventual timeout
3. **Instance Failure During a Compilation**: The message was deleted at pickup, so the request times out
4. **Cross-AZ Communication Latency**: Increased end-to-end response times

### Recovery Mechanisms

**Automatic Recovery:**

- **Draining on Shutdown**: Instances and routers finish the work they have accepted before exiting
- **WebSocket Reconnection**: Automatic reconnection on connection drops
- **Instance Auto-Scaling**: Failed instances replaced automatically

**Operational Recovery:**

- **Manual Queue Purging**: Clear stuck messages during maintenance
- **CE Router Service Restart**: Restart service for persistent issues
- **Traffic Routing**: Disable CE Router rules, revert to direct routing
- **Queue Drain Mode**: Process existing messages without accepting new ones

## Integration with Existing Systems

### Blue-Green Deployment Compatibility

**One Queue Per Color:**

Each environment has a blue and a green compilation queue, and an instance only consumes from its own color's queue. See
[colored-queues-implementation.md](colored-queues-implementation.md).

**Deployment Scenarios:**

1. **Pre-Deployment**: Blue instances handle all compilation work
2. **During Deployment**: Blue instances keep handling all compilation work, as the router sends it to the active color's queue
3. **Post-Deployment**: Green instances handle new requests, blue finishes its queue and remains standby
4. **Rollback**: Traffic routing reverted, blue instances resume primary role

### Compiler Infrastructure Integration

**Seamless Backend Integration:**

- **No Compiler Changes**: Existing compiler configurations unchanged
- **Same Output Formats**: Identical compilation result structures
- **Filter Compatibility**: All existing filters and transformations preserved
- **Tool Integration**: Compiler tools (objdump, readelf, etc.) work unchanged

**Queue Consumer Implementation:**

Backend instances implement queue consumers alongside existing HTTP handlers:
- **Parallel Processing**: HTTP and queue requests processed simultaneously
- **Shared Resources**: Same compiler pool serves both request types
- **Configuration Reuse**: Existing compiler configurations apply to queue work
- **Logging Integration**: Queue processing logged alongside HTTP requests

## Future Enhancements

### Potential Improvements

1. **Priority Queues**: Different priority levels for premium users or urgent requests
2. **Batch Processing**: Group multiple small compilations for efficiency
3. **Metrics Collection**: Enhanced telemetry for performance optimization
4. **Geographic Distribution**: Regional queues for reduced latency

### Scaling Optimizations

1. **Dynamic Timeout Adjustment**: Adaptive timeouts based on queue depth
2. **Predictive Scaling**: Scale instances based on queue growth trends
3. **Resource Right-Sizing**: Optimize CE Router instance types and scaling based on usage patterns

This CE Router-based compilation architecture provides a more robust, scalable, and maintainable approach to handling compilation requests while maintaining full compatibility with existing Compiler Explorer functionality and user experience.
