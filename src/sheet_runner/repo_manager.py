"""
Repo Manager - Clone, cache, and import functions.

Each service (configured on the spreadsheet's config worksheet) maps to a repo/module.
Functions are imported dynamically at runtime.
Supports fixtures for class-based SDKs: a function in the service's own repo that
returns the object tests call methods on.
"""

import importlib
import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

from sheet_runner.sheets import ServiceConfig

logger = logging.getLogger(__name__)


class RepoSetupError(Exception):
    """The service's repo could not be prepared for a run."""


class UnresolvedFunction(Exception):
    """The test's function name doesn't resolve to a callable on the module or fixture."""


@dataclass(frozen=True)
class PreparedRepo:
    """A service's repo after clone/pull, dependency install and import."""

    module: ModuleType
    venv_path: Path
    repo_path: Path

    def get_commit_id(self) -> str:
        """Return the commit ID of the prepared checkout."""
        completed = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=self.repo_path,
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()


@dataclass
class TestContext:
    """Context for a single test invocation."""

    func: Callable[..., Any]
    fixture: Any | None = None

    def teardown(self) -> None:
        """Call the fixture's close() if it has one."""
        close_fixture(self.fixture)


def close_fixture(fixture: Any) -> None:
    """Call the fixture's close() if it has one."""
    close = getattr(fixture, "close", None)
    if close is not None:
        close()


def local_repos() -> dict[str, str]:
    """Read the LOCAL_REPOS dev override: comma-separated `repo_url=local_path` entries.

    Lets a developer test a local checkout without editing the shared sheet. Unset in prod.
    """
    overrides: dict[str, str] = {}
    for entry in os.getenv("LOCAL_REPOS", "").split(","):
        if not entry.strip():
            continue
        url, sep, path = entry.partition("=")
        if not sep or not url.strip() or not path.strip():
            raise ValueError(
                f"LOCAL_REPOS entry must look like 'repo_url=local_path', got {entry!r}"
            )
        overrides[url.strip()] = path.strip()
    return overrides


class RepoManager:
    """Manages cloning, caching, and importing functions."""

    def __init__(self, cache_dir: str = "repos"):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(exist_ok=True)
        # Keyed by (repo, parent_module) so an edited config row never reuses a stale import.
        self._modules: dict[tuple[str, str], ModuleType] = {}

    def _repo_path(self, repo_url: str) -> Path:
        """Get the cache folder for a repo, named after its full source.

        A local path and a remote URL for the same project get separate folders, e.g.
        git@github.com:org/repo.git -> git_github.com_org_repo.git
        """
        return self.cache_dir / re.sub(r"[^\w.-]", "_", repo_url.rstrip("/"))

    def _run(self, args: list[str], cwd: Path | None = None, error: str | None = None) -> None:
        """Run a command, logging it.

        Raises RepoSetupError if it fails, starting with `error` (default: the command
        failed) and ending with the command's exit code and stderr.
        """
        command = " ".join(args)
        logger.info("Running: %s", command)
        try:
            subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            message = f"{error or f'{command} failed'} (exit {e.returncode}): {e.stderr.strip()}"
            logger.error("%s", message)
            raise RepoSetupError(message) from e

    def _clone_repo(self, repo_url: str, repo_path: Path) -> None:
        """Clone a repo with depth 1."""
        self._run(
            ["git", "clone", "--depth", "1", repo_url, str(repo_path)],
            error=f"Could not clone {repo_url}",
        )

    def _pull_repo(self, repo_path: Path) -> None:
        """Pull latest changes for a cached repo."""
        self._run(
            ["git", "pull"],
            cwd=repo_path,
            error=f"Could not pull the latest changes into the cached clone at {repo_path}",
        )

    def _setup_venv(self, repo_path: Path) -> Path:
        """Create isolated venv for a repo. Returns venv path."""
        venv_path = repo_path / ".venv"
        if not venv_path.exists():
            self._run(
                [sys.executable, "-m", "venv", str(venv_path)],
                error=f"Could not create a virtualenv at {venv_path}",
            )
        return venv_path

    def _get_venv_python(self, venv_path: Path) -> str:
        """Get the python executable path for a venv."""
        if sys.platform == "win32":
            return str(venv_path / "Scripts" / "python.exe")
        return str(venv_path / "bin" / "python")

    def _get_venv_site_packages(self, venv_path: Path) -> Path:
        """Get the site-packages path for a venv."""
        if sys.platform == "win32":
            return venv_path / "Lib" / "site-packages"
        # Find the python version directory
        lib_path = venv_path / "lib"
        if lib_path.exists():
            for entry in lib_path.iterdir():
                if entry.name.startswith("python"):
                    return entry / "site-packages"
        raise RuntimeError(f"Could not find site-packages in {venv_path}")

    def _install_deps(self, repo_path: Path, venv_path: Path) -> None:
        """Install dependencies into the repo's venv."""
        python = self._get_venv_python(venv_path)

        # Try pyproject.toml / setup.py first (editable install)
        if (repo_path / "pyproject.toml").exists() or (repo_path / "setup.py").exists():
            self._run(
                [python, "-m", "pip", "install", "-e", str(repo_path), "-q"],
                error=f"Could not install {repo_path.name} and its dependencies",
            )
        # Fall back to requirements.txt
        elif (repo_path / "requirements.txt").exists():
            self._run(
                [python, "-m", "pip", "install", "-r", str(repo_path / "requirements.txt"), "-q"],
                error=f"Could not install {repo_path.name}'s requirements.txt",
            )
        else:
            logger.info("No pyproject.toml, setup.py or requirements.txt in %s", repo_path)

    def _activate(self, repo_path: Path, venv_path: Path) -> None:
        """Put the repo and its venv's site-packages at the front of sys.path.

        They stay there for the rest of the run, because SDKs import some dependencies
        lazily, inside functions (e.g. httpx importing httpcore on first request).
        process_worksheet restores sys.path when the run ends.
        """
        for path in (str(self._get_venv_site_packages(venv_path)), str(repo_path)):
            if path not in sys.path:
                sys.path.insert(0, path)

    def _import_module(self, repo_path: Path, parent_module: str, venv_path: Path) -> ModuleType:
        """Import a module from a repo, using its isolated venv."""
        self._activate(repo_path, venv_path)
        return importlib.import_module(parent_module)

    def _create_fixture(self, factory_path: str, venv_path: Path, repo_path: Path) -> Any:
        """Call a fixture factory ("module:function") and return a fresh instance."""
        module_name, func_name = factory_path.split(":")
        module = self._import_module(repo_path, module_name, venv_path)
        factory = getattr(module, func_name, None)
        if not callable(factory):
            raise AttributeError(f"Fixture factory not found: {factory_path}")
        return factory()

    def setup_repo(self, service: ServiceConfig) -> PreparedRepo:
        """Clone/pull repo, install deps and import the module. Call once per run.

        Clones from the LOCAL_REPOS path instead of the sheet's repo when one is set.
        """
        repo_url = local_repos().get(service.repo, service.repo)
        parent_module = service.parent_module
        repo_path = self._repo_path(repo_url)

        # Clone or pull
        if repo_path.exists():
            self._pull_repo(repo_path)
        else:
            self._clone_repo(repo_url, repo_path)

        # Setup venv and install deps
        venv_path = self._setup_venv(repo_path)
        self._install_deps(repo_path, venv_path)

        # Activate on every run, even when the module is already cached.
        self._activate(repo_path, venv_path)

        # Import and cache module (module caching is fine, just not fixtures)
        key = (repo_url, parent_module)
        if key in self._modules:
            logger.info("Using cached module %s", parent_module)
        else:
            self._modules[key] = self._import_module(repo_path, parent_module, venv_path)
            logger.info("Imported %s", parent_module)
        return PreparedRepo(self._modules[key], venv_path, repo_path)

    def _resolve_function(self, obj: Any, path: str) -> Callable[..., Any]:
        """Resolve a dotted path like 'assembly.get_product_by' to a callable."""
        for part in path.split("."):
            if not hasattr(obj, part):
                raise UnresolvedFunction(f"'{type(obj).__name__}' has no attribute '{part}'")
            obj = getattr(obj, part)
        if not callable(obj):
            raise UnresolvedFunction(f"'{path}' is not callable")
        return obj

    def get_function(
        self,
        service: ServiceConfig,
        repo: PreparedRepo,
        func_name: str,
        fixture_name: str | None,
    ) -> TestContext:
        """Get a function from the repo's module, or from a fresh instance of a named fixture.

        With no fixture_name, func_name is resolved on the module and no fixture is created.
        Supports dotted paths like 'assembly.get_product_by' for nested attributes.
        Returns TestContext with the callable and optional fixture for teardown.
        Raises KeyError if fixture_name isn't one of the service's fixtures.
        """
        if fixture_name is None:
            return TestContext(func=self._resolve_function(repo.module, func_name))

        fixture = self._create_fixture(
            service.fixtures[fixture_name], repo.venv_path, repo.repo_path
        )
        # The caller can only tear down a fixture it receives, so close it here if
        # resolving the method fails, then let the error propagate.
        try:
            method = self._resolve_function(fixture, func_name)
        except BaseException:
            close_fixture(fixture)
            raise
        return TestContext(func=method, fixture=fixture)
