{ lib, python313Packages, rsync, openssh, makeWrapper, sourceDate ? null, shortRev ? null }:

let
  stamped = sourceDate != null && shortRev != null;
  datePart = start: len: builtins.substring start len sourceDate;
  unpad = value: lib.removePrefix "0" value;
  distVersion = if stamped then "${datePart 0 4}.${unpad (datePart 4 2)}.${unpad (datePart 6 2)}" else "0.0.0.dev0";
  displayVersion = if stamped then "${distVersion} (${shortRev})" else distVersion;
in

python313Packages.buildPythonApplication {
  pname = "bdongle";
  version = distVersion;
  pyproject = true;

  src = lib.fileset.toSource {
    root = ../.;
    fileset = lib.fileset.unions [
      ../pyproject.toml
      ../README.md
      ../src
    ];
  };

  postPatch = ''
    substituteInPlace pyproject.toml --replace-fail 'version = "0.0.0.dev0"' 'version = "${distVersion}"'
    substituteInPlace src/brain_dongle/__init__.py --replace-fail "0.0.0.dev0" "${displayVersion}"
  '';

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
