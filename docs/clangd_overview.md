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

One idea does most of the work: **one connection is one worker process, one jail and one clangd**. They are started for
that connection and never used for another. A worker never has to work out whose message it has, because it only ever
has one user.

### From the load balancer to a worker

```mermaid
flowchart TD
    A["Load balancer<br/>picks the least busy healthy host"] --> B{"Front process:<br/>a WebSocket request<br/>from the godbolt.org page?"}
    B -->|"no"| X["403, connection closed"]
    B -->|"yes"| C{"Is there room?"}
    C -->|"no"| Y["Answers 'unavailable: busy'<br/>see 'When there is no room'"]
    C -->|"yes"| D["Starts a new, empty worker process"]
    D --> E["Gives it the connection<br/>and closes its own copy"]
    E --> F["From here on, only this worker<br/>can read or write this connection"]
```

1. **The load balancer** only looks at the request that opens the WebSocket. It picks a host, and the connection stays
   on that host until it closes. It knows nothing about users or their code.
2. **The front process** is the one program on the host that listens for connections. It decides only whether a new
   connection may come in. There is room if all of these are true:
   - the host has fewer than 20 sessions
   - this IP address has fewer than 6 of them
   - fewer than 4 sessions are starting up, and fewer than 2 of those are from this address
   - at least 1 GB of memory is free
3. **The handover.** The front starts a worker and passes it the open connection itself, not the messages. The browser
   sends its code only after that, so the front never reads it. All it keeps is a count of sessions per address.

A worker accepts one connection in its life. If it were ever given a second one, it would stop at once.

### When there is no room

The service doesn't start clangd. It answers `unavailable: busy` and closes the connection. The editor then:

1. Tries again five times, after about 1, 2, 4, 8 and 16 seconds, with some randomness so that not everyone comes back
   at once. Each try is a new connection, so it can reach another host.
2. Shows "Code completion is busy at the moment" once, for 5 seconds. Until then the user sees nothing.
3. Tries at most once a minute from then on, and only while the user is working in that editor.

Typing and compiling carry on as usual. When there is room again, completion starts working without a message.

The worker can also give two other answers:

| Answer | What the editor does |
| --- | --- |
| `unsupported-compiler` | Says that completion isn't available for this compiler. Tries again only when the compiler, options or libraries change |
| `failed`: clangd stopped by itself | Tries again as for `busy`, then says that completion stopped working |

### What the worker decides

The browser's first message names a compiler, options and libraries. It can't name a program to run or a directory to
open. The worker looks the names up in the compiler list, which comes from Compiler Explorer and not from the user.

```mermaid
flowchart TD
    A["First message:<br/>compiler, options, libraries"] --> B{"Is the compiler in our list<br/>and installed?"}
    B -->|"no"| X["Answers 'unavailable:<br/>unsupported-compiler' and ends"]
    B -->|"yes"| C["Takes the paths of the compiler<br/>and libraries from our list"]
    C --> D["Keeps only the user's options<br/>that are known to be safe"]
    D --> E["Starts clangd in a new jail<br/>with only those directories, read-only"]
    E --> F["Tells the editor it is ready"]
```

After that, it checks every message in both directions:

```mermaid
flowchart LR
    M["Message from<br/>the browser"] --> Q{"One of the five<br/>allowed kinds?"}
    Q -->|"yes"| C["clangd"]
    Q -->|"no"| X["Session ends"]
    C --> R{"Answer to a question<br/>this user asked?"}
    R -->|"yes"| B["Back to the browser"]
    R -->|"no"| Z["Not passed on"]
```

| The browser may send | What the worker does |
| --- | --- |
| Open the source, or change it | Passes it to clangd, always as the same single file |
| Ask for completions or hover information | Passes it on and remembers the question's number, so only its answer goes back |
| Cancel a question | Passes it on |
| Anything else, or far too many messages | Ends the session |

The worker copies only the known fields into a new message, so nothing extra comes along. Options that aren't on the
safe list are left out before clangd starts. If clangd ever answers a question that wasn't asked, the session ends.

### Two users on one host

```mermaid
flowchart LR
    U1["User A"] --> W1
    U2["User B"] --> W2
    subgraph HOST["One clangd host"]
        subgraph S2["Only for user B"]
            W2["Worker B"] --> J2["clangd in jail B"]
        end
        subgraph S1["Only for user A"]
            W1["Worker A"] --> J1["clangd in jail A"]
        end
    end
```

- Worker A has no connection to user B, to worker B or to clangd B, so a mistake in it can't send A's code to B.
- Jail A has its own files and its own view of the system. It can't see jail B, or that B exists.
- The source is only in memory. It isn't written to the host's disk or to its logs.
- When the connection closes, clangd, the jail and the worker all end. The next user gets new ones. A session also ends
  after 5 minutes without messages, or after an hour.

If someone did break into clangd itself, the layers below are what stands between them and the other users.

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
