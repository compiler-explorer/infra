# Build image for Anthropic's OSS Scanner (https://github.com/anthropics/oss-scanner).
# The scanner builds this with the repository as the build context and then runs it with no network,
# so everything needed to run the tools and tests is fetched here.
# node is for events-lambda; uv provides Python (the version in .python-version) and the dependencies.
FROM node:22-bookworm
COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

ENV UV_LINK_MODE=copy \
    PYTHONPATH=/src/bin

COPY . /src
WORKDIR /src

RUN make ce && npm ci --prefix events-lambda

# The Python tests and the events-lambda tests. A failure is reported but does not fail the image.
RUN make test || echo "WARNING: make test reported failures"
RUN npm test --prefix events-lambda || echo "WARNING: events-lambda tests reported failures"

# bin/ce_install and bin/ce are the command-line entry points, e.g. `bin/ce_install --help`.
