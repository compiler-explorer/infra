# LSP hosts

These hosts run language servers for the editor and serve them over WebSockets, using `ce-lsp`. For now that is only
clangd, for C++, at `/lsp/c++/ws`. [lsp_overview.md](lsp_overview.md) shows how it works in diagrams.

clangd never runs on a machine that does normal Compiler Explorer compiles, in any environment, not even for a test.

## The host is a compile node with another service

| Part | Where it comes from |
| --- | --- |
| Image | `setup-lsp.sh` runs `setup-node.sh`, removes `compiler-explorer.service` and installs the `ce-lsp` release in `/infra/.deploy` |
| Service | `init/ce-lsp.service`, a copy of `compiler-explorer.service` that starts `init/start-lsp.sh` |
| Mounts, cgroups, AppArmor, kernel settings and the checks before starting | `start-support.sh`, the same functions as `init/start.sh` |
| Security group, SSH, Papertrail and Grafana | As for compile nodes |

What differs:

- `ce-lsp`'s own settings, in `init/start-lsp.sh`.
- There is no IAM role. Nothing on the host uses one.

## The compiler list

`ce-lsp` reads its compilers and libraries from `s3://compiler-explorer/public/lsp/` when it starts and every ten minutes
after that. A blue-green deploy of prod writes them, from the discovery file of that release and its
`c++.amazon.properties`. If that fails, the deploy goes on with a warning and the hosts keep the previous list.

`ce lsp publish-catalogue` writes the list by hand, for any release with `--version`. With `--output DIR` it saves the
files in a directory instead. The names in S3 end in two spaces instead of `++`, because that is how S3 reads the
address the hosts ask for.

A library setting in Compiler Explorer that clangd needs has to be added to `bin/lib/lsp_catalogue.py` as well.

## Building the image

1. Get a release tarball from `ce-lsp` (`scripts/make-release.sh`).
2. Push the branch: the build clones it.
3. `make packer-lsp RELEASE=/path/to/ce-lsp-x.y.z.tar.gz EXTRA_ARGS="-var BRANCH=my-branch"`
4. Before the first host starts, run `ce lsp publish-catalogue` once. A host without a list does not start.
5. Put the image in `lsp_test_image_id` in `terraform/lsp.tf` and apply. That starts one host that the load balancer
   sends nobody to.

## Upgrading clangd

Every host uses one clangd for all compilers, the `CLANGD` line in `init/start-lsp.sh`. It is part of the image, so
installing a new clang on EFS changes nothing here by itself.

1. Install the new clang on EFS as usual.
2. In `ce-lsp`, run the tests against that installation:
   `npm run build && CLANGD=/opt/compiler-explorer/clang-<version>/bin/clangd npx vitest run`
3. Change the `CLANGD` line, build an image and try it on the test host.

Keep the previous image and the old clang until the new ones have proved themselves.
