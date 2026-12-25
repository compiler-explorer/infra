# How clangd works, in pictures

clangd gives the editor completions and hover information for C++. It runs on machines of its own, which never compile
anything. The details are in [clangd.md](clangd.md).

**Status:** the image and the test host are written and tested in a local VM. The route from godbolt.org is written but
not public. Nothing runs on AWS yet.

## 1. Where it sits

Blue is new. Compiles keep going the way they do today.

```mermaid
flowchart LR
    B["Browser"] --> CF["CloudFront<br/>godbolt.org"]
    CF --> ALB["Load balancer"]
    ALB -->|"everything else"| CE["Compiler Explorer<br/>as today"]
    ALB -->|"/clangd/ws"| H["clangd hosts"]
    CE -->|"reads"| EFS[("EFS<br/>compilers and<br/>libraries")]
    H -->|"reads"| EFS
    classDef new fill:#dbeafe,stroke:#1d4ed8,color:#111
    class H new
```

## 2. What happens when someone types

```mermaid
sequenceDiagram
    participant E as Editor
    participant F as Front process
    participant W as Worker
    participant C as clangd in its jail
    E->>F: Opens a WebSocket
    F->>W: Starts a new worker and hands it the socket
    Note over F: No longer sees<br/>the messages
    E->>W: Compiler, options and libraries
    W->>C: Starts clangd in a new jail
    C-->>W: Ready
    W-->>E: Ready
    loop While editing
        E->>W: The source, and "what fits here?"
        W->>C: The same, if it is allowed
        C-->>W: Completions or hover information
        W-->>E: The answer
    end
    E->>W: Closes the tab, or is idle for 5 minutes
    W->>C: Stops it
    Note over W,C: Both are gone,<br/>and the source with them
```

The worker only passes on the few kinds of message that the editor needs. Anything else ends the session.

## 3. How users are kept apart

Each user has a worker, a jail and a clangd that nobody else ever uses.

```mermaid
flowchart LR
    U1["User A"] --> W1
    U2["User B"] --> W2
    subgraph HOST["One clangd host, up to 20 sessions"]
        subgraph S2["Only for user B"]
            W2["Worker"] --> J2["clangd in jail B"]
        end
        subgraph S1["Only for user A"]
            W1["Worker"] --> J1["clangd in jail A"]
        end
    end
```

There is no path from one row to the other, and the service can't open connections to the internet or to the rest of AWS.
The source is only ever in memory. It isn't written to the host's disk or to its logs.

## 4. The layers around one clangd

To reach another user, code that takes over clangd would have to get through all of these, from the inside out.

```mermaid
flowchart TB
    subgraph L1["AWS: no SSH, no stored passwords, a role that can do almost nothing"]
        subgraph L2["Firewall: the service can answer, but not call out"]
            subgraph L3["systemd: own user, read-only system, no privileges, memory limit"]
                subgraph L4["AppArmor: clangd can't start programs or use the network"]
                    subgraph L5["nsjail: sees only the chosen compiler and libraries"]
                        C["clangd, with one user's source"]
                    end
                end
            end
        end
    end
```

All users on a host do share its Linux kernel. Only a virtual machine per user would change that.

## 5. A host checks itself before it starts

```mermaid
flowchart TD
    A["Host starts"] --> B{"Is Compiler Explorer<br/>on this machine?"}
    B -->|"yes"| X["Refuse to start"]
    B -->|"no"| C{"Are the firewall, AppArmor and<br/>kernel settings in place?"}
    C -->|"no"| X
    C -->|"yes"| D{"Is a real clangd<br/>confined in its jail?"}
    D -->|"no"| X
    D -->|"yes"| E["Accept users"]
    X --> Y["The load balancer sends nobody here"]
```

## 6. Upgrading clangd

There is one clangd version for all compilers, and it is part of the image. Installing a new clang on EFS changes
nothing until we build a new image.

```mermaid
flowchart TD
    A["Install the new clang on EFS"] --> B["Run the clangd service's tests with it"]
    B --> C["Build a new image"]
    C --> D["Start a test host, without users"]
    D --> E{"Do we trust it?"}
    E -->|"no"| F["Keep the current hosts"]
    E -->|"yes"| G["Add one new host"]
    G --> H["Take one old host out of service<br/>its editors reconnect"]
    H --> I{"Any old hosts left?"}
    I -->|"yes"| G
    I -->|"no"| J["Done. Keep the previous image,<br/>in case we have to go back"]
```
