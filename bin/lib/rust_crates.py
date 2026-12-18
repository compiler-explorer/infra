from __future__ import annotations

import json
import urllib

from lib.user_agent import ce_user_agent

# User-Agent products; ce_user_agent() adds the contact URL that crates.io's crawler policy asks for.
BUILDER_AGENT = "Compiler Explorer Library Builder"
MANUAL_AGENT = "Compiler Explorer"


class RustCrate:
    def __init__(self, libid, libversion, agent):
        self.libid = libid
        self.version = libversion
        self.cratesio = "https://crates.io"
        self.agent = agent
        self.crateinfo = self.LoadCrateInfo()

    def LoadCrateInfo(self):
        url = f"{self.cratesio}/api/v1/crates/{self.libid}/{self.version}"
        req = urllib.request.Request(url)
        req.add_header("User-Agent", ce_user_agent(self.agent))
        response = urllib.request.urlopen(req)
        data = json.loads(response.read())
        return data

    def GetDownloadUrl(self):
        download_path = self.crateinfo["version"]["dl_path"]
        download_url = f"{self.cratesio}{download_path}"

        return download_url


class TopRustCrates:
    def __init__(self):
        self.cratesio = "https://crates.io"
        self.agent = MANUAL_AGENT

    def list(self, limit=100):
        url = f"{self.cratesio}/api/v1/crates?page=1&per_page={limit}&sort=downloads"
        req = urllib.request.Request(url)
        req.add_header("User-Agent", ce_user_agent(self.agent))
        response = urllib.request.urlopen(req)
        data = json.loads(response.read())

        crates = []

        for crate in data["crates"]:
            crates.append(dict(libid=crate["id"], libversion=crate["max_stable_version"]))

        return crates
