# Compiler Explorer AWS Architecture (Current State)

## High-Level Architecture Diagram

```mermaid
graph TB
    subgraph "Internet"
        User[Users]
    end

    subgraph "CloudFront CDN"
        CF[CloudFront Distribution<br/>godbolt.org]
    end

    subgraph "Route 53"
        R53[Route 53 DNS<br/>godbolt.org]
    end

    subgraph "Application Load Balancer"
        ALB[ALB: GccExplorerApp<br/>Port 80/443]

        subgraph "Listener Rules"
            HTTPS[HTTPS Listener :443]
            HTTP[HTTP Listener :80]

            DefRule["Default Rule - Prod TG"]
            BetaRule["'/beta*' - Beta TG"]
            StagingRule["'/staging*' - Staging TG"]
            GPURule["'/gpu*' - GPU TG"]
            WinRule["'/win*' - Win TGs"]
            AArch64Rule["'/aarch64*' - AArch64 TGs"]
            ProfileRule["'/profile*' - Profile TGs"]

            CompileRule["'/api/compiler/*/compile' - CE Router TGs"]
            CMakeRule["'/api/compiler/*/cmake' - CE Router TGs"]
            BuildRule["'/api/compiler/*/build/*' - CE Router TGs"]
            JobRule["'/api/job/*' - CE Router TGs"]
        end
    end

    subgraph "Target Groups"
        TGProdBlue[TG: Prod-Blue<br/>Port 80]
        TGProdGreen[TG: Prod-Green<br/>Port 80]
        TGBetaBlue[TG: Beta-Blue<br/>Port 80]
        TGBetaGreen[TG: Beta-Green<br/>Port 80]
        TGStagingBlue[TG: Staging-Blue<br/>Port 80]
        TGStagingGreen[TG: Staging-Green<br/>Port 80]
        TGGpuBlue[TG: GPU-Blue<br/>Port 80]
        TGGpuGreen[TG: GPU-Green<br/>Port 80]
        TGWinBlue[TG: Win-Blue<br/>Port 80]
        TGWinGreen[TG: Win-Green<br/>Port 80]
        TGAArchBlue[TG: AArch64-Blue<br/>Port 80]
        TGAArchGreen[TG: AArch64-Green<br/>Port 80]
        TGProfileBlue[TG: Profile-Blue<br/>Port 80]
        TGProfileGreen[TG: Profile-Green<br/>Port 80]

        TGCERouterProd[TG: CE Router Prod<br/>Port 80]
        TGCERouterBeta[TG: CE Router Beta<br/>Port 80]
        TGCERouterStaging[TG: CE Router Staging<br/>Port 80]
    end

    subgraph "Auto Scaling Groups"
        ASGProdBlue[ASG: prod-blue<br/>Min: 0, Max: 40<br/>Spot Instances]
        ASGProdGreen[ASG: prod-green<br/>Min: 0, Max: 40<br/>Spot Instances]
        ASGBetaBlue[ASG: beta-blue]
        ASGBetaGreen[ASG: beta-green]
        ASGStagingBlue[ASG: staging-blue<br/>Min: 0, Max: 4]
        ASGStagingGreen[ASG: staging-green<br/>Min: 0, Max: 4]
        ASGGpuBlue[ASG: gpu-blue<br/>GPU Instances]
        ASGGpuGreen[ASG: gpu-green<br/>GPU Instances]
        ASGWinBlue[ASG: win*-blue<br/>Windows Instances]
        ASGWinGreen[ASG: win*-green<br/>Windows Instances]
        ASGAArchBlue[ASG: aarch64*-blue<br/>ARM Instances]
        ASGAArchGreen[ASG: aarch64*-green<br/>ARM Instances]
        ASGProfileBlue[ASG: profile*-blue<br/>Benchmark Hosts]
        ASGProfileGreen[ASG: profile*-green<br/>Benchmark Hosts]

        ASGCERouterProd[ASG: ce-router-prod]
        ASGCERouterBeta[ASG: ce-router-beta<br/>Min: 1, Max: 10]
        ASGCERouterStaging[ASG: ce-router-staging<br/>Min: 1, Max: 10]
    end

    subgraph "EC2 Instances"
        EC2Prod[EC2 Instances<br/>m5/m6 family<br/>EBS Optimized]
        EC2Beta[EC2 Instances<br/>On-demand]
        EC2Staging[EC2 Instances<br/>On-demand]
        EC2Gpu[EC2 Instances<br/>g4dn.xlarge]
        EC2Win[EC2 Instances<br/>Windows]
        EC2AArch[EC2 Instances<br/>ARM/Graviton]
        EC2Profile[EC2 Instances<br/>c8i.xlarge]
        ConanNode[Conan Node<br/>Static Instance]

        EC2CERouter[CE Router Instances<br/>Node.js<br/>t4g instances]
    end

    subgraph "Storage & Messaging"
        EFS[EFS: Compiler Cache<br/>Shared Storage]
        S3Logs[S3: compiler-explorer-logs]
        S3Static[S3: compiler-explorer]

        DDBRouting[DynamoDB: CompilerRouting<br/>Environment-specific routing decisions]
        SQSProd[SQS: prod-compilation-queue-blue/green.fifo<br/>Compilation requests]
        SQSBeta[SQS: beta-compilation-queue-blue/green.fifo<br/>Compilation requests]
        SQSStaging[SQS: staging-compilation-queue-blue/green.fifo<br/>Compilation requests]
        SQSRemote[SQS: win*/gpu-compilation-queue-blue/green.fifo<br/>Compilation requests]
        SQSExec[SQS: prod/staging-execqueue-*.fifo<br/>Execution requests, shared by both colours]
        WSGateway[API Gateway: WebSocket<br/>events.compiler-explorer.com<br/>Result delivery]
    end

    %% Connections
    User --> CF
    User --> R53
    R53 --> CF
    CF --> ALB

    ALB --> HTTPS
    ALB --> HTTP

    HTTPS --> DefRule
    HTTPS --> BetaRule
    HTTPS --> StagingRule
    HTTPS --> GPURule
    HTTPS --> WinRule
    HTTPS --> AArch64Rule
    HTTPS --> ProfileRule
    HTTPS --> CompileRule
    HTTPS --> CMakeRule

    DefRule -.->|Switchable| TGProdBlue
    DefRule -.->|Switchable| TGProdGreen
    BetaRule -.->|Switchable| TGBetaBlue
    BetaRule -.->|Switchable| TGBetaGreen
    StagingRule -.->|Switchable| TGStagingBlue
    StagingRule -.->|Switchable| TGStagingGreen
    GPURule -.->|Switchable| TGGpuBlue
    GPURule -.->|Switchable| TGGpuGreen
    WinRule -.->|Switchable| TGWinBlue
    WinRule -.->|Switchable| TGWinGreen
    AArch64Rule -.->|Switchable| TGAArchBlue
    AArch64Rule -.->|Switchable| TGAArchGreen
    ProfileRule -.->|Switchable| TGProfileBlue
    ProfileRule -.->|Switchable| TGProfileGreen

    %% CE Router compilation endpoint routing
    CompileRule --> TGCERouterProd
    CompileRule --> TGCERouterBeta
    CompileRule --> TGCERouterStaging
    CMakeRule --> TGCERouterProd
    CMakeRule --> TGCERouterBeta
    CMakeRule --> TGCERouterStaging

    %% CE Router to ASG connections
    TGCERouterProd --> ASGCERouterProd
    TGCERouterBeta --> ASGCERouterBeta
    TGCERouterStaging --> ASGCERouterStaging

    %% CE Router instance connections
    ASGCERouterProd --> EC2CERouter
    ASGCERouterBeta --> EC2CERouter
    ASGCERouterStaging --> EC2CERouter

    TGProdBlue --> ASGProdBlue
    TGProdGreen --> ASGProdGreen
    TGBetaBlue --> ASGBetaBlue
    TGBetaGreen --> ASGBetaGreen
    TGStagingBlue --> ASGStagingBlue
    TGStagingGreen --> ASGStagingGreen
    TGGpuBlue --> ASGGpuBlue
    TGGpuGreen --> ASGGpuGreen
    TGWinBlue --> ASGWinBlue
    TGWinGreen --> ASGWinGreen
    TGAArchBlue --> ASGAArchBlue
    TGAArchGreen --> ASGAArchGreen
    TGProfileBlue --> ASGProfileBlue
    TGProfileGreen --> ASGProfileGreen

    ASGProdBlue --> EC2Prod
    ASGProdGreen --> EC2Prod
    ASGBetaBlue --> EC2Beta
    ASGBetaGreen --> EC2Beta
    ASGStagingBlue --> EC2Staging
    ASGStagingGreen --> EC2Staging
    ASGGpuBlue --> EC2Gpu
    ASGGpuGreen --> EC2Gpu
    ASGWinBlue --> EC2Win
    ASGWinGreen --> EC2Win
    ASGAArchBlue --> EC2AArch
    ASGAArchGreen --> EC2AArch
    ASGProfileBlue --> EC2Profile
    ASGProfileGreen --> EC2Profile

    EC2Prod --> EFS
    EC2Beta --> EFS
    EC2Staging --> EFS
    EC2Gpu --> EFS

    %% CE Router workflow connections
    EC2CERouter --> DDBRouting
    EC2CERouter --> SQSProd
    EC2CERouter --> SQSBeta
    EC2CERouter --> SQSStaging
    EC2CERouter --> SQSRemote
    EC2CERouter --> WSGateway

    %% Instances consume from SQS and respond via WebSocket
    EC2Prod --> SQSProd
    EC2Beta --> SQSBeta
    EC2Staging --> SQSStaging
    EC2Win --> SQSRemote
    EC2Gpu --> SQSRemote

    %% Executions on ARM and benchmark hosts: beta uses prod's queues
    EC2Prod --> SQSExec
    EC2Beta --> SQSExec
    EC2Staging --> SQSExec
    EC2AArch --> SQSExec
    EC2Profile --> SQSExec
    EC2AArch --> WSGateway
    EC2Profile --> WSGateway

    EC2Prod --> WSGateway
    EC2Beta --> WSGateway
    EC2Staging --> WSGateway
    EC2Win --> WSGateway
    EC2Gpu --> WSGateway

    ALB --> S3Logs
    CF --> S3Static
```

## Component Details

### CloudFront Distribution
- **Domain**: godbolt.org, compiler-explorer.com
- **Origin**: ALB (GccExplorerApp)
- **Behaviors**:
  - Static content cached
  - Dynamic content passed through
- **SSL**: ACM certificate for HTTPS

### Application Load Balancer (ALB)
- **Name**: GccExplorerApp
- **Type**: Internet-facing
- **Listeners**:
  - HTTP (80) → Forward to the production target group (CloudFront redirects viewers to HTTPS)
  - HTTPS (443) → Route based on path
- **Health Checks**: `/healthcheck` endpoint
- **Deregistration Delay**: 20 seconds

### Path-Based Routing Rules
| Priority | Path Pattern | Target Group | Environment | Notes |
|----------|-------------|--------------|-------------|-------|
| **Compilation Endpoints** | | | | |
| 70       | `/api/compiler/*/compile` | CE Router Prod | Production | **Smart routing via CE Router** |
| 70       | `/api/compiler/*/cmake`   | CE Router Prod | Production | **Smart routing via CE Router (same rule)** |
| 70       | `/api/compiler/*/build/*`  | CE Router Prod | Production | **Generic build-system endpoint (same rule)** |
| 70       | `/api/job/*`  | CE Router Prod | Production | **Polls for requests answered asynchronously (same rule)** |
| 71       | The same four patterns under `/staging` | CE Router Staging | Staging | **Staging-specific routing** |
| 72       | The same four patterns under `/beta` | CE Router Beta | Beta | **Beta-specific routing** |
| **General Routing** | | | | |
| Default  | `/*`        | Prod         | Production  | Static content, UI |
| 101      | `/beta*`    | Beta         | Beta testing | UI, non-compilation APIs |
| 111      | `/staging*` | Staging      | Pre-prod testing | UI, non-compilation APIs |
| 121      | `/gpu*`     | GPU          | GPU compilers | Direct routing |
| 151      | `/wintest*` | WinTest      | Windows test | Direct routing |
| 161      | `/winstaging*` | WinStaging | Windows staging | Direct routing |
| 171      | `/winprod*` | WinProd      | Windows prod | Direct routing |
| 181      | `/aarch64prod*` | AArch64Prod | ARM execution | Direct routing |
| 191      | `/aarch64staging*` | AArch64Staging | ARM execution staging | Direct routing |
| 211      | `/profileprod*` | ProfileProd | Benchmark execution | Direct routing |
| 221      | `/profilestaging*` | ProfileStaging | Benchmark execution staging | Direct routing |

The compilation rules are not in Terraform: `ce ce-router enable` creates them (`bin/lib/cli/ce_router.py`). The
others are in `terraform/alb.tf`.

### Environment URLs

Environments are selected by **path**, not by hostname. To reach one, use:

| Environment | URL | API example |
|-------------|-----|-------------|
| Prod        | `https://godbolt.org`         | `https://godbolt.org/api/compiler/g142/compile` |
| Beta        | `https://godbolt.org/beta`    | `https://godbolt.org/beta/api/compiler/g142/compile` |
| Staging     | `https://godbolt.org/staging` | `https://godbolt.org/staging/api/compiler/g142/compile` |
| GPU         | `https://godbolt.org/gpu`     | |
| WinProd / WinStaging / WinTest | `https://godbolt.org/winprod` etc. | |

There are no per-environment hostnames. `beta.godbolt.org` and
`beta.compiler-explorer.com` resolve and return 200, but they match no
path rule and fall through to the default rule, so they serve **prod**.
Nothing in the response says so, which makes this an easy way to spend a long
time testing the wrong fleet.

Confirm which environment answered before trusting a result:

```bash
curl -s https://godbolt.org/beta/api/version   # beta's deployed commit
curl -s https://godbolt.org/api/version        # prod's; differs if beta is on its own build
```

Cross-check against `ce --env beta builds current`, which prints the hash beta
is meant to be running.

### CE Router Architecture (Compilation Endpoints)

The CE Router provides intelligent routing for compilation endpoints (`/api/compiler/*/compile`, `/api/compiler/*/cmake` and `/api/compiler/*/build/*`) on prod, beta and staging. It also answers `/api/job/*`: a compile sent with `Prefer: respond-async` that isn't done within its wait gets a 202 and a job, kept in `temp-storage.godbolt.org` under `jobs/<env>/` so any router can answer the polls. CloudFront forwards `Prefer` through the `ce-app` origin request policy, outside the cache key.

#### CE Router Components
- **CE Router ASGs**: Dedicated Auto Scaling Groups per environment (prod, beta, staging)
- **Instance Types**: t4g.medium (ARM-based for efficiency)
- **Technology Stack**: Node.js application
- **Scaling**: CPU-based auto-scaling (limits in `terraform/ce-router.tf`)

#### Hybrid Routing Strategy
1. **Queue-Based Routing** (prod, staging, beta, winprod, winstaging, wintest, gpu):
   - CE Router → DynamoDB lookup → SQS queue → WebSocket response
   - Uses environment-specific FIFO queues for reliable message delivery
   - Instances consume from queues and respond via WebSocket

2. **Direct URL Forwarding** (aarch64prod, profileprod, etc.):
   - CE Router → DynamoDB lookup → Direct HTTP forward to environment URL
   - No queues/WebSocket needed for specialized environments

#### Message Flow
1. **ALB** routes `/api/compiler/*/compile` to appropriate CE Router target group
2. **CE Router** looks up compiler routing in DynamoDB CompilerRouting table
3. **Queue Route**: Subscribe to WebSocket → Send to SQS → Return result
4. **URL Route**: Forward directly to environment URL → Return response

### Auto Scaling Groups

#### Production ASGs (Blue-Green)
- **Blue ASG**: prod-blue (active or standby)
- **Green ASG**: prod-green (active or standby)
- **Instance Types**: m5.large, m6.large, etc. (mixed instances policy)
- **Purchase Options**: 100% Spot instances
- **Scaling**: Target tracking on compilation queue depth and slot utilisation (`terraform/prod-blue-green.tf`)
- **Health Check**: ELB type, 240s grace period
- **Target Groups**: Prod-Blue and Prod-Green (ALB switches between them)
- **State Management**: SSM parameters track active color

#### All Environment ASGs (Blue-Green Enabled)
- **Beta**: beta-blue/green ASGs with blue-green deployment
- **Staging**: staging-blue/green ASGs with blue-green deployment
- **GPU**: gpu-blue/green ASGs with g4dn.xlarge instances for CUDA compilers
- **Windows**: wintest-, winstaging- and winprod-blue/green ASGs with Windows Server instances
- **AArch64**: aarch64staging- and aarch64prod-blue/green ASGs with ARM/Graviton instances
- **Profile**: profilestaging- and profileprod-blue/green ASGs with c8i.xlarge instances for benchmarks

### Target Group Health Checks
- **Protocol**: HTTP
- **Path**: `/healthcheck`
- **Interval**: 10 seconds
- **Timeout**: 8 seconds
- **Healthy Threshold**: 2 checks
- **Unhealthy Threshold**: 3 checks

### Storage Architecture
- **EFS**: Shared filesystem for compiler cache
  - Mounted on the Linux instances that run Compiler Explorer (not on the CE Routers)
  - Burst mode for performance
- **S3 Buckets**:
  - `compiler-explorer`: Static content
  - `compiler-explorer-logs`: ALB access logs
  - `ce-cdn.net`: CDN content

## Request Flow

### General Content Flow
1. **User Request** → godbolt.org
2. **Route 53** → Resolves to CloudFront
3. **CloudFront** → Checks cache, forwards to ALB if needed
4. **ALB** → Routes based on path:
   - `/beta*` → Beta target group (UI, non-compilation)
   - `/staging*` → Staging target group (UI, non-compilation)
   - Default → Production target group (UI, non-compilation)
5. **Target Group** → Selects healthy instance
6. **EC2 Instance** → Processes request
7. **Response** → Returns through ALB → CloudFront → User

### Compilation Request Flow (via CE Router)
1. **User Request** → `/api/compiler/gcc/compile`
2. **Route 53** → Resolves to CloudFront
3. **CloudFront** → Forwards to ALB (compilation not cached)
4. **ALB** → Routes to CE Router target group (based on path pattern)
5. **CE Router** →
   - Looks up compiler routing in DynamoDB
   - **Queue Route**: Subscribes to WebSocket → Publishes to SQS → Waits for result
   - **URL Route**: Forwards directly to environment URL
6. **Backend Instances** →
   - **Queue Route**: Poll SQS → Compile → Publish result to WebSocket
   - **URL Route**: Process compilation directly
7. **CE Router** → Receives result (via WebSocket or direct response)
8. **Response** → Returns through ALB → CloudFront → User

## High Availability Features

- **Multi-AZ Deployment**: Instances spread across availability zones
- **Auto Scaling**: Automatic capacity adjustment based on load
- **Health Checks**: Automatic instance replacement on failure
- **Spot Instance Diversification**: Multiple instance types for availability
- **CloudFront Caching**: Reduces origin load
- **Connection Draining**: 20-second graceful shutdown

## Current Implementation Status

1. **Blue-Green Deployment**: All major environments now support blue-green deployment for zero-downtime deployments
2. **CE Router**: Smart compilation routing implemented for prod, beta, and staging environments with queue-based and URL-based routing strategies
3. **Environments Supported**: prod, beta, staging, gpu, wintest, winstaging, winprod, aarch64staging, aarch64prod, profilestaging, profileprod
4. **Legacy Compatibility**: Monitoring and tooling have been updated to work with blue-green ASG names
5. **Resource Overhead**: Blue-green requires brief 2x capacity during deployments across all environments
6. **Compilation Architecture**: CE Router provides better scalability, reliability, and workload distribution for compilation requests
