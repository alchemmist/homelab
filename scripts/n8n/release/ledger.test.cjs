const { test } = require("node:test");
const assert = require("node:assert/strict");
const { execFile, execFileSync } = require("node:child_process");
const { mkdtempSync, readFileSync, rmSync } = require("node:fs");
const { join } = require("node:path");
const { promisify } = require("node:util");
const { clock } = require("./clock.cjs");

test(
  "isolated PostgreSQL serializes racing generations, persists after restart and rejects duplicates",
  { skip: process.env.CLOCK_TEST_POSTGRES !== "1" },
  async (t) => {
    const dir = mkdtempSync("/tmp/clock-");
    const db = join(dir, "pg");
    const env = { PATH: process.env.PATH, LC_ALL: "C" };
    const command = (name, ...args) =>
      execFileSync(name, args, { env, stdio: "pipe" });
    command("initdb", "-A", "trust", "-D", db, "-U", "owner");
    const start = () =>
      command(
        "pg_ctl",
        "-D",
        db,
        "-l",
        join(dir, "pg.log"),
        "-o",
        `-h '' -k ${dir}`,
        "-w",
        "start",
      );
    const stop = () => command("pg_ctl", "-D", db, "-w", "stop");
    start();
    t.after(() => {
      stop();
      rmSync(dir, { recursive: true, force: true });
    });
    const sql = async (statement, user = "monori_clock_writer") =>
      (
        await promisify(execFile)(
          "psql",
          [
            "-XAtq",
            "-h",
            dir,
            "-U",
            user,
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
            "-c",
            statement,
          ],
          { env },
        )
      ).stdout.trim();
    await sql(
      `CREATE ROLE monori_clock_writer LOGIN; ${readFileSync(join(__dirname, "ledger.sql"), "utf8")}`,
      "owner",
    );
    const ref = { id: "ref", name: "test" };
    const queries = clock({ github: ref, ledger: ref })
      .nodes.filter((n) => n.type.endsWith(".postgres"))
      .map((n) => n.parameters.query);
    const [read, reserve] = queries;
    const claim = (generation, sha, run = 0, attempt = 0, job = 0) =>
      sql(
        `PREPARE claim AS ${reserve}; EXECUTE claim(${generation},'${sha.repeat(40)}',0,${run},${attempt},${job})`,
      );
    assert.equal(await sql(read), "0||0|0|0|f");
    const race = await Promise.all(
      ["a", "b", "a", "c", "b", "c"].map((sha) => claim(0, sha)),
    );
    assert.equal(race.filter((row) => row === "t").length, 1);
    const winner = (await sql(read)).split("|")[1][0];
    stop();
    start();
    assert.equal(await claim(1, winner), "f");
    assert.equal(await claim(1, winner, 11, 1, 77), "t");
    assert.equal(await claim(2, winner, 11, 1, 78), "f");
    assert.equal(await claim(2, winner, 11, 2, 79), "t");
    await assert.rejects(claim(3, winner, 11, 3, 80), /check constraint/);
    await assert.rejects(
      sql("DELETE FROM monori_clock.claim"),
      /permission denied/,
    );
    await assert.rejects(
      sql("UPDATE monori_clock.claim SET reviewed_at = now()"),
      /permission denied/,
    );
    await assert.rejects(
      sql("INSERT INTO monori_clock.claim (reviewed_at) VALUES (now())"),
      /permission denied/,
    );
    await sql(
      "UPDATE monori_clock.claim SET reviewed_at = now() WHERE generation=3",
      "owner",
    );
    assert.match(await sql(read), /^3\|.*\|t$/);
  },
);
