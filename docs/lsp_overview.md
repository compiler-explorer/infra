# How clangd works, in pictures

clangd gives the editor completions and hover information for C++. It runs on machines of its own, which never compile
anything. The details are in [lsp.md](lsp.md).

**Status:** the image and the test host are written and tested in a local VM. The route from godbolt.org is written but
not public. Nothing runs on AWS yet.

## 1. Where it sits

Blue is new. Compiles keep going the way they do today.

```mermaid
flowchart LR
    B["Browser"] --> CF["CloudFront<br/>godbolt.org"]
    CF --> ALB["Load balancer"]
    ALB -->|"everything else"| CE["Compiler Explorer<br/>as today"]
    ALB -->|"/lsp/c++/ws"| H["LSP hosts"]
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

### Which connection belongs to which user?

The service doesn't know who anyone is. There is no login, user name, cookie or session number. **The connection itself
is the identity**: whoever is at the other end of connection A is "user A", for as long as it is open.

```mermaid
flowchart LR
    B1["Browser A"] <-->|"A"| CF["CloudFront"]
    B2["Browser B"] <-->|"B"| CF
    CF <-->|"A"| ALB["Load balancer"]
    CF <-->|"B"| ALB
    ALB <-->|"A"| W1["Worker A<br/>holds only socket A"]
    ALB <-->|"B"| W2["Worker B<br/>holds only socket B"]
```

1. The browser asks to open a WebSocket. CloudFront and the load balancer each open a connection to the next step, and
   from then on those belong to this one WebSocket. They aren't shared with anyone else until it closes.
2. On the host, Linux tells TCP connections apart by the address and port at both ends. Every connection becomes a
   separate socket, and what arrives on one never shows up on another.
3. The front process gives that socket to a new worker and closes its own copy. Worker A now holds socket A and no other.
4. Whatever worker A reads came from browser A, and whatever it writes goes to browser A. It never looks up where an
   answer should go, so there is no lookup that could pick the wrong user.

What follows from this:

- **There is nothing to guess or steal.** No message can say "I am user B" or "continue session 12".
- **A lost connection is over.** The editor opens a new one, gets a new worker and clangd, and sends its source again.
- **Two editors are two "users"**, even in one browser. Each has its own connection and worker.
- **Changing the compiler, options or libraries** also closes the connection and opens a new one.
- **The IP address is only used to count sessions**, for the limit per address. Two people in one office have the same
  address, but separate connections, workers and jails.

### Two users on one machine

User A and user B can be on the same machine at the same time. A can type anything, and could even find a bug that
makes clangd do whatever they want. They must still not be able to get at B's code.

B's code is only ever in three places on the machine, all in memory and all used for B alone:

1. B's connection
2. worker B, the process that handles that connection
3. clangd B, in jail B

A has the same three of their own. Nothing is shared between the two sets:

```mermaid
flowchart LR
    U1["User A"] <-->|"connection A"| W1
    U2["User B"] <-->|"connection B"| W2
    subgraph HOST["One LSP host"]
        subgraph S2["Only for user B"]
            W2["Worker B"] <-->|"private pipe"| J2["Jail B<br/>clangd B"]
        end
        subgraph S1["Only for user A"]
            W1["Worker A"] <-->|"private pipe"| J1["Jail A<br/>clangd A"]
        end
    end
```

### What stops A from reaching B

Suppose A has taken over clangd A completely. This is what they could try from inside jail A:

| A tries to | What stops it |
| --- | --- |
| Read B's code from a file | There is no such file. B's code is never written to disk or to a log. Jail A holds only the compiler and libraries that A chose, some system files, and an empty `/tmp` of its own |
| Look into the memory of worker B or clangd B | Jail A has its own list of processes, with only clangd A in it. B's processes don't exist there. Reading another process's memory is also turned off for the whole machine |
| Send something to B's processes, or listen in | The jail has no network, not even to the machine itself. Its only way out is the pipe to worker A |
| Get worker A to fetch B's code | Worker A doesn't have it. It has one connection, A's, and one clangd, A's |
| Leave something behind for the next user | The compilers and libraries are read-only, and the jail and its `/tmp` are thrown away when A leaves |
| Start another program to get further | AppArmor lets the jail run clangd and nothing else |
| Use up the machine so that B stops working | Each jail gets at most 1.25 GB of memory, 320 threads and one processor core. That can slow B down, but shows A nothing of B's |

The Linux kernel enforces this, not clangd, so it still holds if clangd has a bug.

### What is still shared

- **The compilers and libraries.** Everyone reads the same files. They are public, and nobody can change them from a jail.
- **The Linux kernel.** Someone who takes over clangd *and* has a working exploit for the kernel could get out of the
  jail. Only a virtual machine per user would rule that out.

### How we tested it

All in a local VM, not on AWS yet:

- 20 users edited at once, each with their own name in the code. Nobody ever saw another user's name.
- We ran a hostile program in the jail in place of clangd. It couldn't open files of the host, use the network, get more
  rights or start other programs, and it was stopped at its memory limit.
- Source that tries to `#include` files of the host found nothing.

## 4. From the load balancer to clangd

This is how each connection gets a worker, a jail and a clangd of its own.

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
   - the host has fewer than 30 sessions
   - this IP address has fewer than 25 of them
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
    M["Message from<br/>the browser"] --> Q{"One of the<br/>allowed kinds?"}
    Q -->|"yes"| C["clangd"]
    Q -->|"no"| X["Session ends"]
    C --> R{"Answer to a question<br/>this user asked?"}
    R -->|"yes"| B["Back to the browser"]
    R -->|"no"| Z["Not passed on"]
```

| The browser may send | What the worker does |
| --- | --- |
| Open, change or close a file | Passes it to clangd. At most 3 files are open at once |
| Send a project's other files, so that they can be included | Passes them to clangd. At most 100 files and 4 MB in all |
| Ask for completions or hover information | Passes it on and remembers the question's number, so only its answer goes back |
| Cancel a question | Passes it on |
| Ask whether the connection still works | Answers it itself |
| Anything else, or far too many messages | Ends the session |

Files exist only in the memory of this user's worker and clangd, under names below `/app` in the jail. A name that points
anywhere else ends the session. The worker copies only the known fields into a new message, so nothing extra comes along. Options that aren't on the
safe list are left out before clangd starts. If clangd ever answers a question that wasn't asked, the session ends.

When the connection closes, clangd, the jail and the worker all end. A session also ends after 5 minutes without
messages, or after an hour.

## 5. The layers around one clangd

To reach another user, code that takes over clangd would have to get through all of these, from the inside out.

```mermaid
flowchart TB
    subgraph L1["AWS: no internet access, SSH only from the admin node, no credentials"]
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

## 6. A host checks itself before it starts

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

## 7. Upgrading clangd

There is one clangd version for all compilers, and it is part of the image. Installing a new clang on EFS changes
nothing until we build a new image.

```mermaid
flowchart TD
    A["Install the new clang on EFS"] --> B["Run the service's tests with it"]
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
