# Color-Specific Queues for Blue-Green Deployments

## Overview
This implementation solves the queue consumption overlap issue during blue-green deployments (#1783) by creating separate SQS queues for blue and green deployment colors. This ensures that during deployments, old and new code versions don't process the same compilation requests.

## Architecture

### Queue Structure
Each environment now has two SQS FIFO queues:
- `{environment}-compilation-queue-blue.fifo`
- `{environment}-compilation-queue-green.fifo`

### Routing Logic
The CE Router determines which queue to use based on:
1. Checks the active color from SSM Parameter Store (`/compiler-explorer/{environment}/active-color`)
2. Routes compilation requests to the active color's queue
3. Caches the active color for 30 seconds to reduce SSM API calls

### Instance Consumption
- Blue instances consume only from the blue queue
- Green instances consume only from the green queue
- No overlap during deployments as inactive color's queue receives no new messages

## Deployment Flow

1. **Before Deployment**
   - Active color (e.g., blue) instances consume from blue queue
   - CE Router routes all requests to blue queue
   - Green queue is empty

2. **During Deployment**
   - New instances (green) start and consume from green queue (empty)
   - Blue instances continue processing blue queue
   - CE Router still routes to blue queue (active color)

3. **Traffic Switch**
   - ALB switches traffic to green instances
   - SSM parameter updated to mark green as active
   - The deploy clears the CE Router caches, and the routers start sending new requests to the green queue

4. **After Switch**
   - Green instances process new requests from green queue
   - Blue instances drain remaining messages from blue queue
   - Blue instances can be safely scaled down once queue is empty

## Implementation Details

### Terraform Changes

#### Queue Creation
- `terraform/modules/blue_green/main.tf` creates the color-specific queues
- Module outputs expose both blue and green queue IDs, ARNs, and names

#### Auto-Scaling Policies
- `terraform/beta-blue-green.tf` and `terraform/prod-blue-green.tf` use color-specific queue metrics
- Blue ASG scales based on blue queue depth
- Green ASG scales based on green queue depth

#### IAM Permissions
- The CE Router policy allows access to both colored queues
- The CE Router policy allows SSM GetParameter for the active color lookup
- Instance IAM policies allow access to both queues

### CE Router

The routing module, `src/services/routing.ts` in the [ce-router](https://github.com/compiler-explorer/ce-router)
repository, reads the active color from SSM, caches it, and builds the queue URL from it. A compiler that belongs to
another environment (its routing row has a `queueEnvironment`) uses that environment's active color.

### Instances

`init/start.sh` and `init/start.ps1` read the instance's `Color` tag and pass it to Compiler Explorer as
`--instance-color`. `lib/compilation/sqs-compilation-queue.ts` in the compiler-explorer repository then consumes from
that color's queue.

## Configuration

### SSM Parameters
- `/compiler-explorer/{environment}/active-color`: Current active color (blue/green)

## Testing

### Staging Validation
1. Deploy changes to staging environment
2. Verify both queues are created
3. Test CE Router routing to active color queue
4. Perform blue-green deployment
5. Verify no queue overlap during deployment
6. Confirm clean traffic switch

### Monitoring
- Monitor queue depth for both colors
- Verify auto-scaling responds to correct queue metrics

## Deployment Safety Improvements

To address timing issues where instances appeared healthy but compilers weren't ready:

### Compiler Registration Check
- Added Step 3.5 to blue-green deployments
- Verifies `/api/compilers` endpoint returns a minimum number of compilers
- Controlled with the `--skip-compiler-check` and `--compiler-timeout` flags
- Prevents traffic switching to instances with incomplete compiler discovery

### Integration with Colored Queues
- Ensures instances are ready to consume from their assigned colored queue
- Prevents premature scaling based on queue metrics
- Complements the color separation strategy by ensuring readiness

## Benefits

1. **Clean Separation**: Each deployment color processes its own queue
2. **No Message Loss**: Messages naturally drain from old queue
3. **Predictable Scaling**: Auto-scaling based on color-specific metrics
4. **Safe Deployments**: No risk of mixed code versions processing same requests
5. **Ready State Verification**: Compiler registration checks ensure instances are ready before receiving traffic
