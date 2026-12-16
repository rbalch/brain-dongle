{ lib, python313Packages, rsync, openssh, makeWrapper }:

python313Packages.buildPythonApplication {
  pname = "bdongle";
  version = (lib.importTOML ../pyproject.toml).project.version;
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../pyproject.toml
      ../README.md
      ../src
    ];
  };

  build-system = [ python313Packages.hatchling ];

  # pyproject asks for psycopg[binary]; nixpkgs' deps check ignores the extra and
  # psycopg links libpq itself.
  dependencies = [
    python313Packages.httpx2
    python313Packages.psycopg
    python313Packages.slack-sdk
    python313Packages.slack-bolt
    python313Packages.mcp
    python313Packages.uvicorn
    python313Packages.starlette
  ];

  nativeBuildInputs = [ makeWrapper ];

  # bdongle pull needs rsync and ssh. The SQL migrations
  # ship inside the wheel (brain_dongle/migrations) and are found via importlib.resources.
  postFixup = ''
    wrapProgram $out/bin/bdongle --prefix PATH : ${lib.makeBinPath [ rsync openssh ]}
  '';

  doCheck = false; # the test suite needs Postgres; `make check` runs it

  meta = {
    description = "braindongle collector, ingest and CLI";
    mainProgram = "bdongle";
  };
}
