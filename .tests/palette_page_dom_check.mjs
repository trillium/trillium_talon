// DOM-level check for the palette page: runs the shipped <script> inside a real DOM
// (jsdom), with `fetch` stubbed, and drives the wiring the pure-logic check cannot
// reach — header from /state, search filtering, the slot form, the one POST, and the
// fix-guide a failed run shows.
//
//   npm install --prefix /tmp/palette-jsdom jsdom
//   NODE_PATH=/tmp/palette-jsdom/node_modules node .tests/palette_page_dom_check.mjs//
// Skips (exit 0) when jsdom is not installed: it is not a dependency of this repo.
// This is jsdom, not a phone — layout, touch and iOS behaviour stay unverified.

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const pagePath =
    process.argv[2] ??
    fileURLToPath(
        new URL("../trillium/palette_feed/page.html", import.meta.url),
    );

// jsdom is not a dependency of this repo, so it may be installed anywhere: next to this
// script (`npm install jsdom` in the repo) or under a NODE_PATH prefix.
let JSDOM;
try {
    JSDOM = createRequire(import.meta.url)("jsdom").JSDOM;
} catch {
    try {
        const fromCwd = createRequire(process.cwd() + "/noop.js");
        JSDOM = fromCwd("jsdom").JSDOM;
    } catch {
        console.log(
            "skip: jsdom not installed (npm install --prefix /tmp/palette-jsdom jsdom)",
        );
        process.exit(0);
    }
}

let checks = 0;
const failures = [];
const ok = (cond, what) => {
    checks += 1;
    if (!cond) failures.push(what);
};
const eq = (actual, expected, what) => {
    checks += 1;
    if (actual !== expected) {
        failures.push(
            `${what}: got ${JSON.stringify(actual)}, want ${JSON.stringify(expected)}`,
        );
    }
};

const TOKEN = "dom-check-token-" + "x".repeat(24);
const COMMANDS = [
    {
        id: "c1",
        rule: "playback now",
        kind: "literal",
        slots: [],
        context: "a.talon",
    },
    {
        id: "c2",
        rule: "play pause",
        kind: "literal",
        slots: [],
        context: "a.talon",
    },
    {
        id: "c3",
        rule: "(abbreviate | brief) {user.abbreviation}",
        kind: "list",
        slots: [{ name: "user.abbreviation", type: "list", n: 826 }],
        context: "b.talon",
    },
    {
        id: "c4",
        rule: "window snip",
        kind: "literal",
        slots: [],
        context: "c.talon",
    },
];
const STATE = {
    host: "mbp-test",
    app: { name: "Finder" },
    window: { title: "notes.md" },
    modes: ["all", "command"],
    language: "python",
    commands_rev: "rev1",
};

const requests = [];
let executeStatus = 200;
let executeBody = { ok: true, matched_rule: "playback now", path: "p" };

const dom = new JSDOM(readFileSync(pagePath, "utf8"), {
    url: "http://127.0.0.1:7399/",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(window) {
        window.fetch = (url, init = {}) => {
            requests.push({ url, init });
            let status = 200,
                body = {};
            if (url.startsWith("/state")) body = STATE;
            else if (url.startsWith("/lists/"))
                body = { name: "x", entries: ["open", "close"] };
            else if (url.startsWith("/execute")) {
                status = executeStatus;
                body = executeBody;
            } else
                body = {
                    commands_rev: "rev1",
                    count: COMMANDS.length,
                    commands: COMMANDS,
                };
            return Promise.resolve({
                ok: status >= 200 && status < 300,
                status,
                headers: { get: () => (status === 429 ? "1" : null) },
                json: () => Promise.resolve(body),
                text: () => Promise.resolve(JSON.stringify(body)),
            });
        };
    },
});

const { window } = dom;
const doc = window.document;
const tick = (ms = 0) => new Promise((r) => window.setTimeout(r, ms));
const text = (id) => doc.getElementById(id).textContent;
const rows = () => [...doc.querySelectorAll("#results li.cmd")];
const search = (value) => {
    const box = doc.getElementById("q");
    box.value = value;
    box.dispatchEvent(new window.Event("input", { bubbles: true }));
};

await tick(20);
doc.dispatchEvent(new window.Event("DOMContentLoaded", { bubbles: true }));
await tick(20);

// ---- the header from /state -----------------------------------------------------
eq(text("host"), "mbp-test", "the header shows the host from /state");
eq(
    text("context"),
    "Finder \u2014 notes.md",
    "the header shows app and window title",
);
ok(text("chips").includes("command"), "the header shows the active modes");
ok(
    requests.some((r) => r.url.startsWith("/state")),
    "the page polls /state",
);
const stateReq = requests.find((r) => r.url.startsWith("/state"));
eq(
    stateReq.init.headers,
    undefined,
    "reads are made with no Authorization header",
);

// ---- search over /commands ------------------------------------------------------
eq(rows().length, 0, "no rows before a query");
search("play");
await tick(90);
eq(rows().length, 2, "search filters the command list");
search("playback");
await tick(90);
ok(
    rows()[0].querySelector(".rule").textContent.includes("playback now"),
    "the better hit is the first row",
);
eq(rows().length, 1, "a longer match drops the weaker rule");
search("pbnow");
await tick(90);
eq(rows().length, 1, "a subsequence query still finds a command");
search("window snip");
await tick(90);
ok(
    rows()[0].querySelector(".rule").textContent.includes("window snip"),
    "a literal rule renders",
);
eq(text("count"), "1 of 4 commands", "the count line reports the filter");

// ---- the page holds no credential at all ---------------------------------------
eq(doc.getElementById("token"), null, "the page has no token field");
eq(
    Object.keys(window.localStorage).length,
    0,
    "the page writes nothing to local storage before the intro is dismissed",
);
// ---- first-run block ------------------------------------------------------------
const intro = doc.getElementById("intro");
ok(!intro.hidden, "the first-run block shows on a first visit");
ok(
    intro.textContent.includes("voice commands") &&
        intro.textContent.includes("Tip:"),
    "the first-run block says what the page is and gives one search tip",
);
doc.getElementById("intro-dismiss").click();
ok(intro.hidden, "Got it hides the first-run block");
eq(
    window.localStorage.getItem("palette_intro_dismissed"),
    "1",
    "dismissal is remembered in local storage",
);
ok(stateReq.init.headers === undefined, "reads carry no headers");
ok(
    !/Authorization|Bearer/.test(readFileSync(pagePath, "utf8")),
    "the page sends no credentials",
);

// ---- tapping a literal rule runs it --------------------------------------------
search("window snip");
await tick(90);
rows()[0].querySelector(".tap").click();
await tick(30);
const run = requests.find((r) => r.url.startsWith("/execute"));
ok(run, "tapping a literal command POSTs /execute");
eq(run.init.method, "POST", "the run is a POST");
eq(run.init.headers.Authorization, undefined, "the run carries no token");
eq(
    Object.keys(run.init.headers).join(","),
    "Content-Type",
    "the run sends only a content type",
);
eq(run.url, "/execute", "the run URL carries nothing extra");
eq(JSON.parse(run.init.body).phrase, "window snip", "the run sends the phrase");
eq(JSON.parse(run.init.body).id, "c4", "the run sends the command id");
await tick(30);
ok(text("toast").includes("Ran:"), "a successful run is confirmed");
ok(!doc.getElementById("toast").hidden, "the confirmation is visible");

// ---- a slotted rule opens a form instead of a doomed request -------------------
const before = requests.filter((r) => r.url.startsWith("/execute")).length;
search("abbreviate");
await tick(90);
ok(
    rows()[0].querySelector(".sub").textContent.includes("needs a value"),
    "a slotted rule is marked as needing a value",
);
rows()[0].querySelector(".tap").click();
await tick(30);
eq(
    requests.filter((r) => r.url.startsWith("/execute")).length,
    before,
    "tapping a slotted rule does not fire a bare request",
);
const form = rows()[0].querySelector(".form");
ok(form, "a slotted rule opens a form");
eq(form.querySelectorAll("select").length, 1, "the (a | b) group is a select");
eq(form.querySelectorAll("input").length, 1, "the {list} slot is an input");
eq(
    form.querySelector("select").value,
    "abbreviate",
    "the first alternative is the default",
);
eq(
    form.querySelector("input").getAttribute("list"),
    form.querySelector("datalist").id,
    "the list slot is wired to its datalist suggestions",
);
eq(
    form.querySelector("datalist").options.length,
    2,
    "list suggestions are fetched",
);
ok(
    form.textContent.includes("abbreviate {user.abbreviation}"),
    "the form previews the phrase it would send",
);

form.querySelector("select").value = "brief";
form.querySelector("input").value = "b64";
form.querySelector(".primary").click();
await tick(30);
const filled = requests.filter((r) => r.url.startsWith("/execute")).pop();
eq(
    JSON.parse(filled.init.body).phrase,
    "brief b64",
    "the form fills the slots in order",
);

// ---- a failed run shows the fix-guide, never bare JSON -------------------------
executeStatus = 401;
executeBody = { ok: false, error: "unauthorized" };
search("play pause");
await tick(90);
rows()[0].querySelector(".tap").click();
await tick(30);
const guide = doc.getElementById("guide");
ok(
    guide.textContent.includes("will not run commands from this page"),
    "a 401 explains that the Mac still wants a token",
);
ok(
    guide.textContent.includes("palette_feed_open_execute"),
    "the guide names the Mac setting that opens /execute",
);
ok(
    !/paste|localStorage/i.test(guide.textContent),
    "the guide asks for no credential",
);
ok(!/unauthorized/.test(guide.textContent), "the guide never shows raw JSON");
ok(
    doc.querySelector("#guide .card .buttons"),
    "the guide offers the next action",
);

// An earlier success toast may still be in the DOM; Refresh hides it.
doc.getElementById("refresh").click();
await tick(30);
executeStatus = 503;
executeBody = {
    ok: false,
    error: "engine_inactive",
    hint: "The speech engine is not running on this machine.",
};
search("play pause");
await tick(90);
rows()[0].querySelector(".tap").click();
await tick(30);
ok(
    guide.textContent.includes(
        "The speech engine is not running on this machine.",
    ),
    "engine_inactive shows the hint text",
);
ok(
    doc.getElementById("toast").hidden || !/\bRan:/.test(text("toast")),
    "engine_inactive is not shown as success",
);

executeStatus = 423;
executeBody = { ok: false, error: "not_in_command_mode" };
search("play pause");
await tick(90);
rows()[0].querySelector(".tap").click();
await tick(30);
ok(guide.textContent.includes("not in command mode"), "423 explains the mode");
ok(guide.textContent.includes("Run anyway"), "423 offers Run anyway");
guide.querySelector("#guide .primary").click();
await tick(30);
const forced = requests.filter((r) => r.url.startsWith("/execute")).pop();
eq(forced.url, "/execute?force=1", "Run anyway retries with force=1");

executeStatus = 0;
search("play pause");
await tick(90);
// a dead feed: fetch rejects
window.fetch = (url, init = {}) => {
    requests.push({ url, init });
    if (url.startsWith("/state") || url.startsWith("/commands")) {
        return Promise.resolve({
            ok: true,
            status: 200,
            headers: { get: () => null },
            json: () =>
                Promise.resolve(
                    url.startsWith("/state")
                        ? STATE
                        : {
                              commands_rev: "rev1",
                              count: COMMANDS.length,
                              commands: COMMANDS,
                          },
                ),
            text: () => Promise.resolve("{}"),
        });
    }
    return Promise.reject(new TypeError("Failed to fetch"));
};
search("play pause");
await tick(90);
rows()[0].querySelector(".tap").click();
await tick(30);
ok(
    guide.textContent.includes("Cannot reach the Mac at 127.0.0.1:7399"),
    "a dead feed names the host it could not reach",
);
ok(
    guide.textContent.includes("tailnet"),
    "a dead feed says to check the tailnet",
);

// ---- recents and favorites (fresh page loads, controlled storage) -------------
const pageHtml = readFileSync(pagePath, "utf8");
async function load({ seed = {}, broken = false } = {}) {
    const calls = [];
    const d = new JSDOM(pageHtml, {
        url: "http://127.0.0.1:7399/",
        runScripts: "dangerously",
        pretendToBeVisual: true,
        beforeParse(w) {
            if (broken) {
                Object.defineProperty(w, "localStorage", {
                    get() {
                        throw new Error("storage blocked");
                    },
                });
            } else {
                for (const [k, v] of Object.entries(seed))
                    w.localStorage.setItem(k, v);
            }
            w.fetch = (url, init = {}) => {
                calls.push({ url, init });
                let body = {
                    commands_rev: "rev1",
                    count: COMMANDS.length,
                    commands: COMMANDS,
                };
                if (url.startsWith("/state")) body = STATE;
                else if (url.startsWith("/execute"))
                    body = {
                        ok: true,
                        matched_rule: JSON.parse(init.body).phrase,
                    };
                return Promise.resolve({
                    ok: true,
                    status: 200,
                    headers: { get: () => null },
                    json: () => Promise.resolve(body),
                    text: () => Promise.resolve(JSON.stringify(body)),
                });
            };
        },
    });
    const w = d.window;
    const t = (ms = 0) => new Promise((r) => w.setTimeout(r, ms));
    await t(20);
    w.document.dispatchEvent(
        new w.Event("DOMContentLoaded", { bubbles: true }),
    );
    await t(20);
    const D = w.document;
    const api = {
        w,
        D,
        t,
        calls,
        search: async (v) => {
            const b = D.getElementById("q");
            b.value = v;
            b.dispatchEvent(new w.Event("input", { bubbles: true }));
            await t(90);
        },
        results: () => [...D.querySelectorAll("#results li.cmd")],
        recents: () =>
            [...D.querySelectorAll("#recents li .rule")].map(
                (n) => n.textContent,
            ),
        favorites: () =>
            [...D.querySelectorAll("#favorites li .rule")].map(
                (n) => n.textContent,
            ),
        stored: (k) => {
            try {
                return w.localStorage.getItem(k);
            } catch {
                return undefined;
            }
        },
        run: async (q) => {
            await api.search(q);
            api.results()[0].querySelector(".tap").click();
            await t(30);
        },
        runs: () => calls.filter((c) => c.url.startsWith("/execute")),
    };
    return api;
}

{
    const a = await load();
    eq(a.recents().length, 0, "no Recent list on a first visit");
    eq(a.favorites().length, 0, "no Favorites list on a first visit");
    eq(a.D.getElementById("shortcuts").textContent, "", "no empty headings");
    eq(a.w.localStorage.length, 0, "loading the page writes nothing");

    // 12 distinct literal commands is not available; use the 3 literals plus re-runs.
    await a.run("playback now");
    await a.run("play pause");
    await a.run("window snip");
    eq(
        a.recents().join("|"),
        "window snip|play pause|playback now",
        "recents are newest first",
    );
    await a.run("playback now");
    eq(
        a.recents().join("|"),
        "playback now|window snip|play pause",
        "re-running moves a recent to the top, once",
    );
    eq(
        JSON.parse(a.stored("palette_recents")).length,
        3,
        "recents persist as JSON under a namespaced key",
    );

    // tapping a recent runs it again
    const before = a.runs().length;
    a.D.querySelectorAll("#recents li .tap")[1].click();
    await a.t(30);
    eq(a.runs().length, before + 1, "tapping a recent POSTs /execute");
    eq(
        JSON.parse(a.runs().at(-1).init.body).phrase,
        "window snip",
        "a recent re-runs its own phrase",
    );
    eq(a.recents()[0], "window snip", "the re-run recent moves to the top");

    // the cap: ten pushes through the real page via the stored list
    const many = Array.from({ length: 10 }, (_, n) => ({
        phrase: "old " + n,
        id: "",
        rule: "",
    }));
    const b = await load({ seed: { palette_recents: JSON.stringify(many) } });
    eq(b.recents().length, 10, "stored recents reload");
    await b.run("playback now");
    eq(b.recents().length, 10, "an eleventh run keeps the list at 10");
    eq(b.recents()[0], "playback now", "the new run is on top");
    ok(!b.recents().includes("old 9"), "the oldest recent fell off");

    // favorites: toggle, persist across reload, unstar
    await a.search("play pause");
    const star = a.results()[0].querySelector(".star");
    ok(star, "every command row has a star toggle");
    eq(
        star.getAttribute("aria-pressed"),
        "false",
        "a command starts unstarred",
    );
    star.click();
    eq(
        star.getAttribute("aria-pressed"),
        "true",
        "tapping the star favorites it",
    );
    eq(
        a.favorites().join("|"),
        "play pause",
        "a favorite appears in the Favorites section",
    );
    const favState = a.stored("palette_favorites");
    ok(
        favState && JSON.parse(favState).length === 1,
        "favorites persist under a namespaced key",
    );

    const c = await load({ seed: { palette_favorites: favState } });
    eq(c.favorites().join("|"), "play pause", "favorites survive a reload");
    eq(
        c.D.querySelector("#favorites li .star").getAttribute("aria-pressed"),
        "true",
        "a reloaded favorite shows as starred",
    );
    const cRuns = c.runs().length;
    c.D.querySelector("#favorites li .tap").click();
    await c.t(30);
    eq(c.runs().length, cRuns + 1, "tapping a favorite runs it");
    await c.search("play pause");
    eq(
        c.results()[0].querySelector(".star").getAttribute("aria-pressed"),
        "true",
        "the result row is starred too",
    );
    c.D.querySelector("#favorites li .star").click();
    eq(c.favorites().length, 0, "unstarring removes it from Favorites");
    eq(
        JSON.parse(c.stored("palette_favorites")).length,
        0,
        "unstarring is persisted",
    );
    eq(
        c.results()[0].querySelector(".star").getAttribute("aria-pressed"),
        "false",
        "the result row's star clears too",
    );

    // a slotted favorite still opens its form
    await c.search("abbreviate");
    c.results()[0].querySelector(".star").click();
    c.D.querySelector("#favorites li .tap").click();
    await c.t(30);
    ok(
        c.D.querySelector("#favorites li .form"),
        "a slotted favorite opens its form instead of a bare run",
    );

    // corrupt storage: bad JSON and wrong shapes
    for (const bad of [
        "{not json",
        "null",
        '{"a":1}',
        '"str"',
        "[1,null,{}]",
    ]) {
        const d = await load({
            seed: { palette_recents: bad, palette_favorites: bad },
        });
        eq(d.recents().length, 0, "corrupt recents (" + bad + ") are ignored");
        eq(
            d.favorites().length,
            0,
            "corrupt favorites (" + bad + ") are ignored",
        );
        await d.run("play pause");
        eq(
            d.recents().join("|"),
            "play pause",
            "the page recovers from corrupt recents (" + bad + ")",
        );
        d.w.close();
    }

    // storage throwing on every access: page still works, nothing persists
    const e = await load({ broken: true });
    ok(
        !e.D.getElementById("intro").hidden,
        "with storage blocked the first-run block shows",
    );
    await e.run("playback now");
    eq(
        e.recents().join("|"),
        "playback now",
        "recents still work in memory with storage blocked",
    );
    await e.search("play pause");
    e.results()[0].querySelector(".star").click();
    eq(
        e.favorites().join("|"),
        "play pause",
        "favorites still work in memory with storage blocked",
    );
    eq(e.runs().length, 1, "execute still works with storage blocked");
    await e.search("window");
    eq(e.results().length, 1, "search still works with storage blocked");
    e.D.getElementById("intro-dismiss").click();
    ok(
        e.D.getElementById("intro").hidden,
        "dismissing the intro does not throw with storage blocked",
    );
    for (const x of [a, b, c, e]) x.w.close();
}

// ---- the remote view: buttons that follow the app in front ----------------------
// The ask: a home screen remote whose big buttons change with the app in front, every
// button runs the real Talon command, Repeat last and Reverse always visible. Labels
// are what the MacBook's Talon served for Infinitary and Chrome.
{
    const button = (label, n) => ({
        label,
        phrase: label,
        id: "id" + String(n).padStart(8, "0"),
        rule: label,
    });
    const group = (title, own, labels, from = 0) => ({
        title,
        own,
        context: "user." + title.replace(/ /g, "_") + ".talon",
        buttons: labels.map((l, i) => button(l, from + i)),
    });
    const INFINITARY = {
        rev: "inf1",
        app: { name: "Infinitary", bundle: "com.getinfinitary.infinitary" },
        count: 9,
        groups: [
            group("infinitary actions", true, [
                "choice one",
                "choice two",
                "choice three",
                "choice four",
                "card next",
                "card previous",
            ]),
            group("cursorless", false, ["tutorial next", "tutorial previous", "tutorial restart"], 50),
        ],
        repeater: { repeat: "card next", reverse: "pondering enable" },
    };
    // The first 26 of the 86 Rango buttons Chrome had.
    const RANGO = ["go input", "marker refresh", "go sound", "go playing", "go muted", "go last sound", "mute this", "unmute this", "mute next", "unmute next", "mute all", "unmute all", "pin tab this", "unpin tab this", "go root", "page next", "page last", "tab split", "tab back", "tab ahead", "tab behind", "tab close other", "tab close left", "tab close right", "tab close first", "tab close final"];
    const CHROME = {
        rev: "chr1",
        app: { name: "Google Chrome", bundle: "com.google.Chrome" },
        count: 30,
        groups: [
            group("chrome", true, ["profile switch", "full screen"], 100),
            group("find", false, ["hunt next", "hunt previous"], 110),
            group("rango", false, RANGO, 120),
        ],
        repeater: { repeat: "tab next", reverse: "tab (last | previous)" },
    };

    const calls = [];
    const intervals = [];
    let remote = INFINITARY;
    let repeaterFails = false;
    const d = new JSDOM(pageHtml, {
        url: "http://127.0.0.1:7399/#remote",
        runScripts: "dangerously",
        pretendToBeVisual: true,
        beforeParse(w) {
            // The poll runs on demand below instead of on a clock.
            w.setInterval = (fn) => intervals.push(fn) && intervals.length;
            w.fetch = (url, init = {}) => {
                calls.push({ url, init });
                let status = 200;
                let body = { commands_rev: "rev1", count: COMMANDS.length, commands: COMMANDS };
                if (url.startsWith("/state")) body = STATE;
                else if (url.startsWith("/remote")) {
                    if (url === "/remote?rev=" + remote.rev) status = 304;
                    body = remote;
                } else if (url.startsWith("/execute"))
                    body = { ok: true, matched_rule: JSON.parse(init.body).phrase };
                else if (url.startsWith("/repeater")) {
                    const what = JSON.parse(init.body).do;
                    body = { ok: true, did: what, label: remote.repeater[what] };
                    if (repeaterFails) {
                        status = 500;
                        body = { ...body, ok: false, error: "repeater_failed" };
                    }
                }
                return Promise.resolve({
                    ok: status >= 200 && status < 300,
                    status,
                    headers: { get: () => null },
                    json: () => Promise.resolve(body),
                    text: () => Promise.resolve(JSON.stringify(body)),
                });
            };
        },
    });
    const w = d.window;
    const D = w.document;
    const t = (ms = 0) => new Promise((r) => w.setTimeout(r, ms));
    await t(20);
    D.dispatchEvent(new w.Event("DOMContentLoaded", { bubbles: true }));
    await t(40);
    const pads = () => [...D.querySelectorAll("#remote-groups .pad")];
    const labels = (pad) => [...pad.querySelectorAll("button")].map((b) => b.textContent);
    const poll = async () => {
        for (const fn of intervals) fn();
        await t(30);
    };
    const visible = (id) => {
        for (let n = D.getElementById(id); n; n = n.parentElement)
            if (n.hidden) return false;
        return true;
    };

    ok(visible("remote"), "#remote opens the remote view");
    ok(!visible("searchview"), "the remote view hides the search list");
    eq(D.getElementById("view-remote").getAttribute("aria-selected"), "true", "the Remote tab is selected");
    eq(
        [...D.querySelectorAll("#remote-groups h2")].map((h) => h.textContent).join("|"),
        "infinitary actions|cursorless",
        "Infinitary's own group heads the remote, the tag group follows",
    );
    eq(
        labels(pads()[0]).join("|"),
        "choice one|choice two|choice three|choice four|card next|card previous",
        "Infinitary's buttons are drawn in the order /remote gives",
    );
    eq(D.getElementById("repeat-sub").textContent, "card next", "Repeat says what it would repeat");
    eq(D.getElementById("reverse-sub").textContent, "pondering enable", "Reverse says what it would do");

    calls.length = 0;
    pads()[0].querySelectorAll("button")[4].click();
    await t(40);
    const run = calls.find((c) => c.url.startsWith("/execute"));
    ok(run, "tapping a remote button posts /execute");
    if (run) {
        eq(JSON.parse(run.init.body).phrase, "card next", "the tap sends the button's phrase");
        eq(JSON.parse(run.init.body).id, "id00000004", "the tap sends the button's command id");
    }

    calls.length = 0;
    D.getElementById("repeat").click();
    await t(40);
    const repeat = calls.find((c) => c.url.startsWith("/repeater"));
    ok(repeat && JSON.parse(repeat.init.body).do === "repeat", "Repeat last posts repeat to /repeater");
    ok(D.getElementById("toast").textContent.includes("Repeated: card next"), "Repeat says what it repeated");
    calls.length = 0;
    D.getElementById("reverse").click();
    await t(40);
    const reverse = calls.find((c) => c.url.startsWith("/repeater"));
    ok(reverse && JSON.parse(reverse.init.body).do === "reverse", "Reverse posts reverse to /repeater");
    ok(visible("toast"), "a Reverse that ran shows its result");
    repeaterFails = true;
    D.getElementById("reverse").click();
    await t(40);
    ok(
        D.getElementById("guide").textContent.includes("Reverse did not work: pondering enable"),
        "a Reverse that failed says so",
    );
    ok(!visible("toast"), "a failed Reverse does not leave the last tap's success up");
    repeaterFails = false;
    [...D.querySelectorAll("#guide button")].find((b) => b.textContent === "Try again").click();
    await t(40);
    eq(D.getElementById("guide").textContent, "", "Try again runs Reverse again and clears the failure");
    ok(
        D.getElementById("toast").textContent.includes("Reversed: pondering enable"),
        "the retried Reverse says it ran",
    );

    calls.length = 0;
    await poll();
    ok(calls.some((c) => c.url === "/remote?rev=inf1"), "the poll asks for a newer remote than it has");
    eq(labels(pads()[0])[4], "card next", "an unchanged remote (304) keeps its buttons");

    remote = CHROME;
    await poll();
    eq(
        [...D.querySelectorAll("#remote-groups h2")].map((h) => h.textContent).join("|"),
        "chrome|find",
        "Chrome in front: the remote redraws with Chrome's groups",
    );
    eq(labels(pads()[0]).join("|"), "profile switch|full screen", "Chrome's own buttons come first");
    eq(D.getElementById("repeat-sub").textContent, "tab next", "Repeat follows the new last command");
    const fold = D.querySelector("#remote-groups details");
    ok(fold && !fold.open, "Rango's 26 buttons start folded");
    eq(fold && fold.querySelector("summary").textContent, "rango \u00b7 26 buttons", "the fold says what it holds");
    fold.open = true;
    fold.dispatchEvent(new w.Event("toggle"));
    remote = { ...CHROME, rev: "chr2", repeater: { repeat: "hunt next", reverse: "hunt previous" } };
    await poll();
    ok(D.querySelector("#remote-groups details").open, "a fold the person opened stays open when the remote redraws");

    D.getElementById("view-search").click();
    await t(20);
    ok(visible("searchview"), "the Search tab shows the search list");
    ok(!visible("remote"), "the Search tab hides the remote");
    ok(visible("repeatbar"), "Repeat last and Reverse stay visible on the search view");
    eq(D.getElementById("repeat-sub").textContent, "hunt next", "the search view says what Repeat would repeat");
    w.close();
}

if (failures.length) {
    console.log(
        `FAIL ${failures.length}/${checks} checks:\n- ${failures.join("\n- ")}`,
    );
    window.close();
    process.exit(1);
}
console.log(`ok: ${checks} DOM checks passed (jsdom, ${pagePath})`);
// The page polls /state on a timer, so the jsdom event loop never drains on its own.
window.close();
process.exit(0);
