# AArch64 Execution Workflow and Architecture

## Overview

Compiler Explorer implements a sophisticated distributed execution model for AArch64 (ARM64) architectures. Unlike traditional environments where compilation and execution happen on the same instance, AArch64 uses a **split architecture** where x86 instances handle compilation and user interaction, while dedicated ARM64 instances handle execution in worker mode.

This document describes the complete workflow, architecture, and operational model for AArch64 execution in Compiler Explorer.

## Simplified Use-Case Flow

```mermaid
sequenceDiagram
    participant User
    participant NonWorker as Non-Worker Instance<br/>(x86)
    participant S3 as S3 Bucket<br/>Executable Packages
    participant SQS as SQS Queue<br/>aarch64-linux-cpu.fifo
    participant WS as WebSocket API<br/>API Gateway + Lambda
    participant Worker as Worker Instance<br/>(ARM64)

    User->>NonWorker: 1. Submit code for compilation
    NonWorker->>NonWorker: 2. Cross-compile to ARM64 binary
    NonWorker->>S3: 3. Upload package with hash
    NonWorker->>WS: 4. Subscribe to GUID
    NonWorker->>SQS: 5. Queue execution request<br/>{guid, hash, params}

    Worker->>SQS: 6. Poll for work (continuous)
    SQS->>Worker: 7. Return execution message
    Worker->>S3: 8. Download package by hash
    Worker->>Worker: 9. Execute ARM64 binary
    Worker->>WS: 10. Send results with GUID
    WS->>NonWorker: 11. Route results to subscriber
    NonWorker->>User: 12. Display execution output
```

### Key Interactions Explained

1. **User → Non-Worker**: User submits code for compilation and execution
2. **Non-Worker → S3**: Compiled ARM64 binary packaged and uploaded with unique hash
3. **Non-Worker → WebSocket**: Subscribes to GUID to receive results
4. **Non-Worker → SQS**: Execution request queued with GUID, package hash, and parameters
5. **Worker → SQS**: Polls queue for execution requests (continuous)
6. **Worker → S3**: Downloads executable package using hash from message
7. **Worker → Local**: Executes ARM64 binary in native environment
8. **Worker → WebSocket**: Sends execution results with GUID
9. **WebSocket → Non-Worker**: Routes results to subscriber based on GUID
10. **Non-Worker → User**: Displays execution output

## Architecture Comparison

### Traditional Single-Instance Model

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Traditional Environment (x86)                        │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  [User Request] → [Compilation] → [Local Execution] → [Results]         │
│                        │                │                               │
│                        ↓                ↓                               │
│                   [Same Instance]   [Same Instance]                     │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### AArch64 Split Architecture Model

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        AArch64 Split Architecture                       │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│ ┌─────────────────────┐                    ┌─────────────────────┐      │
│ │   x86 Instances     │                    │ AArch64 Instances   │      │
│ │  (Main/Requesters)  │                    │   (Workers)         │      │
│ ├─────────────────────┤                    ├─────────────────────┤      │
│ │ • User Interface    │                    │ • No Compilers      │      │
│ │ • Compilation       │                    │ • Pure Execution    │      │
│ │ • Result Display    │◄────WebSocket─────►│ • Queue Processing  │      │
│ │ • is_worker=false   │                    │ • is_worker=true    │      │
│ └─────────────────────┘                    └─────────────────────┘      │
│           │                                           ▲                 │
│           ▼                                           │                 │
│ ┌─────────────────────────────────────────────────────────────────────┐ │
│ │                         SQS FIFO Queue                              │ │
│ │                  execqueue-aarch64-linux-cpu                        │ │
│ └─────────────────────────────────────────────────────────────────────┘ │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

## Detailed Component Interactions

```mermaid
graph LR
    subgraph nw [Non-Worker x86]
        NW[Web UI Compiler]
    end

    subgraph w [Worker ARM64]
        WK[Queue Processor]
    end

    subgraph infra [Infrastructure]
        S3[S3 Packages]
        SQS[SQS Queue]
        WS[WebSocket API]
        DDB[DynamoDB]
        LMB[Lambda Functions]
    end

    NW -->|1 Upload binary| S3
    NW -->|2 Subscribe GUID| WS
    NW -->|3 Queue job| SQS

    WK -->|4 Poll work| SQS
    WK -->|5 Download| S3
    WK -->|6 Send results| WS

    WS -->|7 Route to subscriber| NW

    WS <--> DDB
    WS <--> LMB

    classDef nonWorker fill:#bbdefb,stroke:#0277bd,color:#000
    classDef worker fill:#e1bee7,stroke:#7b1fa2,color:#000
    classDef service fill:#c8e6c9,stroke:#388e3c,color:#000

    class NW nonWorker
    class WK worker
    class S3,SQS,WS,DDB,LMB service
```

## Configuration Differences

### Normal Production Instance Configuration

```properties
# etc/config/compiler-explorer.amazon.properties
execqueue.remote_archs_url=https://api.compiler-explorer.com/get_remote_execution_archs
execqueue.queue_url=https://sqs.us-east-1.amazonaws.com/052730242331/prod-execqueue
execqueue.events_url=wss://events.compiler-explorer.com/prod
execqueue.is_worker=false  # ← Main instance, handles user requests
```

### AArch64 Worker Instance Configuration

```properties
# etc/config/compiler-explorer.aarch64prod.properties
httpRoot=/aarch64prod
restrictToLanguages=none

execqueue.queue_url=https://sqs.us-east-1.amazonaws.com/052730242331/prod-execqueue
execqueue.events_url=wss://events.compiler-explorer.com/prod
execqueue.is_worker=true  # ← Worker mode, runs queued executions

# ARM64-specific paths
heaptrackPath=/opt/compiler-explorer/heaptrack-aarch64-v1.3.0
libSegFaultPath=/opt/compiler-explorer/glibc-tools-arm64
```

**Key Differences:**
- **`is_worker=true`**: Enables worker mode, which runs queued executions
- **`restrictToLanguages=none`**: No languages, and so no compilers, on the workers
- **ARM64-specific tools**: Custom paths for ARM64 debugging tools
- **Same queue/events URLs**: Connects to same infrastructure as main instances

## Complete Execution Workflow

### 1. User Submits AArch64 Compilation Request

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          Step 1: User Request                           │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  User compiles C++ code targeting AArch64:                              │
│  • Compiler: aarch64-linux-gnu-g++                                      │
│  • Target: ARM64/AArch64 architecture                                   │
│  • Execution requested: "Run" button clicked                            │
│                                                                         │
│  Request handled by: x86 main instance (prod)                           │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 2. Compilation Phase (x86 Instance)

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     Step 2: Compilation on x86                          │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Main x86 instance:                                                     │
│  1. Runs aarch64-linux-gnu-g++ (cross-compiler)                         │
│  2. Produces ARM64 executable binary                                    │
│  3. Analyzes binary metadata (arch, OS, instruction set)                │
│  4. Creates execution package with binary + metadata                    │
│  5. Uploads package to S3 with unique hash                              │
│                                                                         │
│  Key Decision Point:                                                    │
│  • Binary analysis reveals: architecture=aarch64, os=linux              │
│  • matchesCurrentHost(execTriple) = false (x86 ≠ aarch64)               │
│  • RemoteExecutionQuery.isPossible(execTriple) = true                   │
│  → Triggers remote execution workflow                                   │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 3. Remote Execution Initiation

```
┌─────────────────────────────────────────────────────────────────────────┐
│                  Step 3: Remote Execution Setup                         │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Main instance creates RemoteExecutionEnvironment:                      │
│                                                                         │
│  1. Generate unique GUID: "abc123def-456-789..."                        │
│  2. Create SqsExecuteRequester with queue URL                           │
│  3. Create EventsWsWaiter for result subscription                       │
│  4. Connect to WebSocket: wss://events.compiler-explorer.com/prod       │
│  5. Send "subscribe-with-ack: abc123def-456-789..." and await the ack   │
│                                                                         │
│  Execution message prepared:                                            │
│  {                                                                      │
│    "guid": "abc123def-456-789...",                                      │
│    "hash": "sha256:executable-package-hash",                            │
│    "params": {                                                          │
│      "args": ["--input", "user-provided-args"],                         │
│      "stdin": "user-input-data"                                         │
│    },                                                                   │
│    "timeoutMs": 20000, "queueWaitMs": 0, "wantsStatus": true            │
│  }                                                                      │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 4. Queue Submission and Auto-Scaling

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Step 4: SQS Queue & Auto-Scaling                     │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Message sent to SQS FIFO queue:                                        │
│  Queue: prod-execqueue-aarch64-linux-cpu.fifo                           │
│  • MessageGroupId: the request's GUID                                   │
│  • MessageDeduplicationId: hash(message body)                           │
│                                                                         │
│  Auto-Scaling triggers:                                                 │
│  1. CloudWatch monitors queue depth                                     │
│  2. Current state: 8 messages, 2 instances                              │
│  3. Backlog per instance: 8 ÷ 2 = 4 (> target of 3)                     │
│  4. ASG launches another Graviton instance                              │
│  5. Instance warmup: ~3-4 minutes                                       │
│                                                                         │
│  See: sqs_scaling_aarch64.md for detailed scaling mechanics             │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 5. Worker Instance Initialization

```
┌─────────────────────────────────────────────────────────────────────────┐
│                   Step 5: AArch64 Worker Startup                        │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  New Graviton instance boots with is_worker=true:                       │
│                                                                         │
│  1. Application starts in worker mode (with no compilers)               │
│  2. initHostSpecialties() - determines host capabilities                │
│  3. startExecutionWorkerThread() launches execqueue.worker_threads loops│
│  4. Each loop long-polls the SQS queue                                  │
│  5. Connects to WebSocket: wss://events.compiler-explorer.com/prod      │
│                                                                         │
│  Worker loops (runWorkerLoop(), running concurrently):                  │
│  • Starts are slightly staggered                                        │
│  • All poll queue: prod-execqueue-aarch64-linux-cpu.fifo                │
│  • A loop backs off for a few seconds after an error                    │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 6. Message Processing and Execution

```
┌─────────────────────────────────────────────────────────────────────────┐
│                     Step 6: Execution Processing                        │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Worker thread receives message:                                        │
│                                                                         │
│  1. SQS.receiveMessage() - gets execution request                       │
│  2. Parse JSON message body                                             │
│  3. Extract: guid, executable hash, execution parameters                │
│  4. SQS.deleteMessage() - remove from queue (prevents reprocessing)     │
│                                                                         │
│  LocalExecutionEnvironment executes:                                    │
│  1. Downloads executable package from S3                                │
│  2. Extracts binary and metadata                                        │
│  3. Sets up ARM64 execution environment                                 │
│  4. Runs binary with user-provided parameters                           │
│  5. Captures output and execution metrics                               │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 7. Result Communication via WebSocket

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    Step 7: Result Transmission                          │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Worker sends results via WebSocket:                                    │
│                                                                         │
│  1. PersistentEventsSender.send(guid, result)                           │
│  2. Uses its open connection to: wss://events.compiler-explorer.com/prod│
│  3. Send JSON message:                                                  │
│                                                                         │
│     {                                                                   │
│       "guid": "abc123def-456-789...",                                   │
│       "code": 0,                                                        │
│       "stdout": [{"text": "Hello, AArch64 World!"}],                    │
│       "stderr": [],                                                     │
│       "execTime": 245,                                                  │
│       "timedOut": false,                                                │
│       "okToCache": true                                                 │
│     }                                                                   │
│                                                                         │
│  A result too large for the WebSocket is stored, and its s3Key is sent. │
│                                                                         │
│  WebSocket relay (AWS API Gateway + Lambda):                            │
│  • Lambda events-sendmessage.js receives message                        │
│  • Looks up subscribers for GUID in DynamoDB                            │
│  • Relays message to waiting main instance                              │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

### 8. Result Reception and User Display

```
┌─────────────────────────────────────────────────────────────────────────┐
│                      Step 8: Result Reception                           │
├─────────────────────────────────────────────────────────────────────────┤
│                                                                         │
│  Main x86 instance receives result:                                     │
│                                                                         │
│  1. EventsWsWaiter.data() receives WebSocket message                    │
│  2. Parse execution result JSON                                         │
│  3. Calculate total time (includes network overhead)                    │
│  4. Update result.processExecutionResultTime                            │
│  5. Close WebSocket connection                                          │
│                                                                         │
│  Final result processing:                                               │
│  • Combine compilation + execution results                              │
│  • Apply any necessary transformations                                  │
│  • Cache results if okToCache=true                                      │
│  • Send HTTP response to user's browser                                 │
│                                                                         │
│  User sees:                                                             │
│  • Output: "Hello, AArch64 World!"                                      │
│  • Execution time: 245ms + network overhead                             │
│  • Exit code: 0 (success)                                               │
│  • Architecture: ARM64 (executed remotely)                              │
│                                                                         │
└─────────────────────────────────────────────────────────────────────────┘
```

## Component Deep Dive

### Worker Mode (`is_worker=true`)

When an instance starts with `is_worker=true`, the application behavior changes significantly:

**Normal Mode vs Worker Mode:**

| Aspect | Normal Mode | Worker Mode |
|--------|-------------|-------------|
| **Web Interface** | Full Express.js server with routes | Same server, but no languages or compilers to offer |
| **User Requests** | Handles compilation + execution | No user interaction |
| **Compiler Discovery** | Full compiler scanning | None (no languages are enabled) |
| **SQS Integration** | Only sends messages | Receives and processes messages |
| **WebSocket Role** | Waits for results | Sends results |
| **Scaling Model** | Compilation queue-based scaling | Execution queue depth-based scaling |

**Worker Initialization:**

When an instance starts with `is_worker=true`, the application:
1. Determines host execution capabilities via `initHostSpecialties()`
2. Launches worker threads via `startExecutionWorkerThread()`

**Worker Thread Behavior:**

The worker mode runs `execqueue.worker_threads` concurrent loops that:
- Long-poll the SQS queue
- Process one message at a time
- Start with a slight offset to stagger operations
- Drop a message whose requester has already stopped waiting
- Continue polling until shutdown, when they finish what they have started

### SQS Queue Architecture

**Queue Naming Convention:**
```
Base URL: https://sqs.us-east-1.amazonaws.com/052730242331/prod-execqueue
Architecture-specific: prod-execqueue-aarch64-linux-cpu.fifo
```

**Queue Selection Logic:**

The system dynamically constructs queue URLs based on the execution triple:
- Base URL: `prod-execqueue`
- Architecture triple: `aarch64-linux-cpu`
- Final queue: `prod-execqueue-aarch64-linux-cpu.fifo`

This allows different architectures to have dedicated queues while sharing the same base infrastructure.

**FIFO Queue Properties:**
- **Message Deduplication**: Based on content hash
- **Message Group**: One group per request (its GUID), so a stuck message does not hold up the others. SQS therefore does
  not promise any order between requests

### WebSocket Communication Infrastructure

**Architecture Components:**

1. **AWS API Gateway WebSocket API**: `wss://events.compiler-explorer.com/prod`
2. **Lambda Functions**: Handle connection lifecycle and message routing
3. **DynamoDB Table**: Tracks active connections and subscriptions

**Lambda Functions:**

The WebSocket infrastructure uses three Lambda functions in the `events-lambda/` directory:

1. **`events-onconnect.js`**: Handles new WebSocket connections, stores connection ID in DynamoDB
2. **`events-sendmessage.js`**: Routes messages between connections based on GUID subscriptions
3. **`events-ondisconnect.js`**: Cleans up connection data when clients disconnect

**Communication Flow:**

1. **Main Instance**: Connects to WebSocket, subscribes to GUID
2. **Worker Instance**: Connects to WebSocket, publishes results to GUID
3. **Lambda**: Routes messages between connections based on GUID subscriptions
4. **DynamoDB**: Stores connection-to-subscription mappings

### Execution Environment Selection

**Decision Logic:**

The `base-compiler.ts` module determines where to execute compiled binaries:

1. **Binary Analysis**: Examines the compiled executable to determine target architecture
2. **Host Matching**: Checks if current host can execute this architecture
3. **Remote Execution Check**: Queries available remote architectures via API
4. **Execution Path**: Routes to local or remote execution based on availability

If the architecture doesn't match the current host and remote execution is available, the system uses `runExecutableRemotely()` to send the job to appropriate workers.

### Remote Architecture Discovery System

**Architecture Discovery API:**

The system uses a Lambda function accessible at `https://api.compiler-explorer.com/get_remote_execution_archs` to discover available remote execution architectures.

**Lambda Function Details:**
- **Function**: `get_remote_execution_archs.py`
- **Data Source**: DynamoDB tables (the `aarch64-linux-cpu` entries are manually maintained; Terraform adds the `amd64-linux-profile` ones)
- **Table Names**: `{env}-remote-exec-archs` (e.g., `prod-remote-exec-archs`, `staging-remote-exec-archs`)
- **Response**: JSON array of architecture triples (e.g., `["aarch64-linux-cpu", "riscv64-linux-cpu"]`)

**DynamoDB Table Structure:**
```
Table: prod-remote-exec-archs
Entries:
  - triple: "aarch64-linux-cpu"  (ARM64 Linux)
  - triple: "amd64-linux-profile"  (benchmark hosts, see profile_execution.md)
  - triple: "other-arch-cpu"     (Future architectures)
```

**API Usage:**
- Production: `GET https://api.compiler-explorer.com/get_remote_execution_archs`
- Staging: `GET https://api.compiler-explorer.com/get_remote_execution_archs?env=staging`

**Infrastructure Components (Terraform):**
- Lambda function: `aws_lambda_function.get_remote_execution_archs`
- API Gateway route: `GET /get_remote_execution_archs`
- IAM role: Read-only access to DynamoDB tables
- CloudWatch logs: 7-day retention

This architecture discovery system allows operators to control which architectures support remote execution by updating the DynamoDB tables, without requiring code changes. Compiler Explorer instances read the list once, when they start.

## Operational Characteristics

### Performance Characteristics

**Execution Timeline Components:**

The AArch64 execution workflow involves several phases, each contributing to the total execution time:

- **Compilation Phase**: Cross-compilation happens on x86 instances using standard compilation times
- **Queue Operations**: Message submission and processing through SQS FIFO queues
- **Auto-Scaling Impact**: Extra capacity requires instance launch and application warmup
- **Package Transfer**: S3 upload/download operations for executable packages
- **Actual Execution**: Native ARM64 binary execution on worker instances
- **Result Communication**: WebSocket message routing back to requesting instances

**Scaling Behavior:**

- **No Scaling From Zero**: An empty group never scales itself up, and only a deployment starts the first instance. Until then executions time out
- **Minimum Instance Maintenance**: Each deployment sets a minimum of at least one instance
- **Concurrent Processing**: Multiple worker threads per instance for improved throughput

### Error Handling and Resilience

**Failure Scenarios and Recovery:**

1. **Worker Instance Failure**:
   - The message was deleted when the worker picked it up, so the execution is lost
   - Main instance times out, and the user sees an error
   - Auto-scaling launches replacement instance

2. **WebSocket Connection Failure**:
   - Main instance timeout after configured duration
   - Returns error to user with appropriate message
   - Worker instance continues processing (message still deleted)

3. **S3 Package Download Failure**:
   - Worker reports execution error via WebSocket
   - Main instance receives error result
   - User sees "The program to run was not found in storage" or "Internal error when remotely executing"

4. **Queue Processing Errors**:
   - Worker thread continues polling (error logged)
   - Message already deleted, so it is not retried
   - Error result sent via WebSocket

### Cost Optimization

**Resource Efficiency:**

- **Spot Instances**: Graviton spot instances for cost savings
- **Minimum Instance Count**: At least one instance maintained to avoid cold start delays
- **Shared Infrastructure**: Beta uses prod's queue, WebSocket stage and workers. Staging has its own
- **Concurrent Processing**: Several executions per instance maximize utilization

**Monitoring and Observability:**

- **CloudWatch Metrics**: Queue depth, scaling activities, execution counts
- **Application Logs**: Execution results, error rates, performance metrics
- **WebSocket Events**: Connection lifecycle, message routing success/failure

## Blue-Green Integration

### How Blue-Green Deployment Affects AArch64 Workflow

**Queue Sharing:**
Both blue and green AArch64 ASGs monitor the **same SQS queue**:
- Production: `prod-execqueue-aarch64-linux-cpu.fifo`
- Staging: `staging-execqueue-aarch64-linux-cpu.fifo`

**Deployment Scenarios:**

1. **Normal Operation** (blue active):
   - Blue ASG: All running instances processing queue
   - Green ASG: 0 instances (scaled down)
   - All executions handled by blue instances

2. **During Deployment** (blue→green transition):
   - Blue ASG: Existing instances continue processing
   - Green ASG: New instances scale up, join queue processing
   - Both colors process same queue simultaneously

3. **Post-Deployment** (green active):
   - Blue ASG: Keeps processing the shared queue until it is scaled down
   - Green ASG: Handles all executions once blue is scaled down

**Advantages:**
- **Seamless Transitions**: No execution queue disruption during deployments
- **Load Distribution**: Both colors can process executions during deployment
- **Consistent Scaling**: Same SQS metrics drive scaling for both colors

For detailed blue-green deployment mechanics, see: [SQS Scaling Documentation](sqs_scaling_aarch64.md)

## Future Considerations

### Potential Enhancements

1. **Multi-Architecture Support**: Extend model to other architectures (RISC-V, MIPS, etc.) either through native instances where available or emulation on existing worker types (since AWS only offers x86_64, ARM64, and GPU-enabled instances)
2. **Execution Priorities**: Priority queues for different user tiers
3. **Batch Processing**: Multiple executions per queue message

### Monitoring and Optimization Opportunities

1. **Queue Depth Analysis**: Optimize target messages-per-instance
2. **WebSocket Latency**: Monitor and optimize result delivery times
3. **Worker Efficiency**: Tune concurrent execution limits
4. **Cost Analysis**: Balance performance vs. cost for different instance types

This architecture provides a robust, scalable, and cost-effective solution for executing AArch64 binaries while maintaining the user experience of traditional single-instance compilation and execution.
