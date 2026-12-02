"use strict";

const csrf = document.querySelector(
    'meta[name="csrf-token"]'
).content;

const form = document.getElementById("download-form");
const mediaURL = document.getElementById("media-url");
const filename = document.getElementById("filename");
const submitButton = document.getElementById("submit-button");
const formMessage = document.getElementById("form-message");
const connectionStatus = document.getElementById("connection-status");

const activeList = document.getElementById("active-jobs");
const historyList = document.getElementById("history-jobs");

const clearHistory = document.getElementById("clear-history");
const historyMessage = document.getElementById("history-message");

let historyBusy = false;

const cards = new Map();

let refreshing = false;
let refreshTimer = null;

const POLL_INTERVAL = 2000;


function element(tag, className = "", text = "") {
    const node = document.createElement(tag);

    if (className) node.className = className;

    node.textContent = text;

    return node;
}


function message(node, text, error = false) {
    node.textContent = text;
    node.classList.toggle("error", error);
    node.hidden = !text;
}


async function api(path, method = "GET", data = undefined) {
    const options = {
        method,
        credentials: "same-origin",
        cache: "no-store",
        headers: {},
        signal: AbortSignal.timeout(15000),
    };

    if (method !== "GET") {
        options.headers["X-CSRF-Token"] = csrf;
    }

    if (data !== undefined) {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(data);
    }

    const response = await fetch(path, options);

    if (response.status === 401) {
        window.location.assign("/login");
        throw new Error("Authentication required.");
    }

    if (!response.ok) {
        const result = await response.json().catch(() => ({}));

        throw new Error(
            result.error || `Request failed (${response.status}).`
        );
    }

    return response.json();
}


function jobPath(job) {
    return "/api/jobs/" + encodeURIComponent(job.id);
}


function localTime(value) {
    if (!value) return "";

    const date = new Date(value);

    if (Number.isNaN(date.getTime())) return "";

    return date.toLocaleString();
}


function historyTime(value) {
    if (!value) return "";

    const date = new Date(value);

    if (Number.isNaN(date.getTime())) return "";

    const now = new Date();
    const yesterday = new Date(now);

    yesterday.setDate(yesterday.getDate() - 1);

    const time = date.toLocaleTimeString(undefined, {
        hour: "numeric",
        minute: "2-digit",
    });

    if (date.toDateString() === now.toDateString()) {
        return "Today, " + time;
    }

    if (date.toDateString() === yesterday.toDateString()) {
        return "Yesterday, " + time;
    }

    const options = {
        month: "short",
        day: "numeric",
    };

    if (date.getFullYear() !== now.getFullYear()) {
        options.year = "numeric";
    }

    return date.toLocaleDateString(undefined, options)
        + ", " + time;
}


function mediaIcon(job) {
    if (job.status === "failed") return "file-warning";

    if (job.status === "cancelled") return "file";

    const output = (job.outputs[0] || "").toLowerCase();

    if (/\.(m4a|mp3|flac|aac|opus|ogg|wav|alac|aiff|wma)$/.test(output)) {
        return "file-audio";
    }

    if (/\.(mp4|m4v|mkv|mov|webm|avi|ts|mpeg|mpg)$/.test(output)) {
        return "file-video";
    }

    return "file";
}


function jobTitle(job) {
    if (job.outputs.length) return job.outputs[0];

    if (job.filename) return job.filename;

    try {
        return new URL(job.url).hostname;
    } catch {
        return "Media download";
    }
}


function displayURL(value) {
    // Avoid displaying query tokens in the compact history view.
    try {
        const url = new URL(value);
        const host = url.hostname.toLowerCase();
        const video = url.searchParams.get("v");

        if (
            (host === "youtube.com" ||
             host.endsWith(".youtube.com")) &&
            url.pathname === "/watch" &&
            video && /^[A-Za-z0-9_-]{11}$/.test(video)
        ) {
            return url.hostname + "/watch?v=" + video;
        }

        return url.hostname + url.pathname;
    } catch {
        return value;
    }
}


async function jobAction(job, action, button) {
    button.disabled = true;

    try {
        await api(jobPath(job) + "/" + action, "POST");
        await refresh();
    } catch (error) {
        message(connectionStatus, error.message, true);
        button.disabled = false;
    }
}


function actionButton(job, action, label, disabled = false) {
    const button = element("button", "", label);

    button.type = "button";
    button.disabled = disabled;

    button.addEventListener("click", () => {
        jobAction(job, action, button);
    });

    return button;
}


async function loadLog(card) {
    if (!card.details.open || card.logLoading) return;

    card.logLoading = true;

    try {
        const response = await fetch(
            jobPath(card.job) + "/log",
            {
                credentials: "same-origin",
                cache: "no-store",
                signal: AbortSignal.timeout(15000),
            }
        );

        if (!response.ok) {
            throw new Error(`Log unavailable (${response.status}).`);
        }

        const content = await response.text();

        if (content !== card.log.textContent) {
            const atBottom =
                card.log.scrollHeight -
                card.log.scrollTop -
                card.log.clientHeight < 24;

            card.log.textContent = content;

            if (atBottom) {
                card.log.scrollTop = card.log.scrollHeight;
            }
        }
    } catch (error) {
        card.log.textContent = error.message;
    } finally {
        card.logLoading = false;
    }
}


function createCard(job) {
    const root = element("article", "job");

    const heading = element("div", "job-heading");
    const title = element("h3");
    const status = element("span", "job-status");

    heading.append(title, status);

    const mediaBadge = element("span", "media-badge");
    const mediaGlyph = element("span", "media-glyph");

    mediaBadge.setAttribute("aria-hidden", "true");
    mediaBadge.append(mediaGlyph);
    mediaBadge.hidden = true;

    const url = element("a", "job-url");
    url.target = "_blank";
    url.rel = "noopener noreferrer";
    const meta = element("p", "job-meta");
    const progress = element("progress");

    progress.max = 100;
    progress.setAttribute("aria-label", "Stream download progress");

    const phase = element("p", "job-phase");
    const error = element("p", "message error");
    const files = element("div", "job-files");
    const actions = element("div", "job-actions");

    const details = element("details");
    const summary = element("summary", "", "Diagnostic log");
    const log = element("pre", "", "Loading log...");

    details.append(summary, log);

    const separator = element("div", "history-divider");
    separator.setAttribute("aria-hidden", "true");
    separator.hidden = true;

    root.append(
        mediaBadge, heading, url, meta, progress, phase,
        error, files, separator, actions, details
    );

    const card = {
        root, title, status, url, meta,
        mediaBadge, mediaGlyph, separator,
        progress, phase, error, files,
        actions, details, log, job,
        logLoading: false,
        actionSignature: null,
        fileSignature: null,
    };

    details.addEventListener("toggle", () => {
        if (details.open) loadLog(card);
    });

    return card;
}


function updateCard(card, job) {
    const previousStatus = card.job.status;

    card.job = job;

    const labels = {
        queued: "Queued",
        running: "Running",
        completed: "Completed",
        failed: "Failed",
        cancelled: "Cancelled",
    };

    const terminal = !["queued", "running"].includes(job.status);

    card.root.classList.toggle("compact", terminal);

    card.mediaBadge.hidden = !terminal;
    card.separator.hidden = !terminal;

    if (terminal) {
        card.mediaBadge.className =
            "media-badge " + job.status;

        card.mediaGlyph.className =
            "media-glyph icon-" + mediaIcon(job);
    }

    const titleText = jobTitle(job);
    const mainFile = (job.files || []).find(file =>
        file.name === titleText && file.available && file.url
    );

    const titleSignature = JSON.stringify([
        titleText, mainFile ? mainFile.url : null
    ]);

    if (card.titleSignature !== titleSignature) {
        card.title.replaceChildren();

        if (mainFile) {
            const link = element("a", "", titleText);
            link.href = mainFile.url;
            link.download = "";
            card.title.append(link);
        } else {
            card.title.textContent = titleText;
        }

        card.titleSignature = titleSignature;
    }

    card.status.className = "job-status " + job.status;
    card.status.textContent = job.cancel_requested &&
        job.status === "running"
        ? "Cancelling..."
        : (labels[job.status] || job.status);

    card.url.textContent = displayURL(job.url);

    try {
        const source = new URL(job.url);

        if (["http:", "https:"].includes(source.protocol)) {
            card.url.href = source.href;
        } else {
            card.url.removeAttribute("href");
        }
    } catch {
        card.url.removeAttribute("href");
    }

    const dateValue = job.finished_at || job.created_at;

    card.meta.textContent = terminal
        ? historyTime(dateValue)
        : localTime(dateValue);

    card.meta.title = localTime(dateValue);

    card.details.firstElementChild.textContent =
        terminal ? "Log" : "Diagnostic log";

    card.progress.hidden = job.status !== "running";

    if (job.progress === null) {
        card.progress.removeAttribute("value");
    } else {
        card.progress.value = job.progress;
    }

    const phase = [];

    if (job.phase) phase.push(job.phase);

    if (job.progress !== null && job.status === "running") {
        phase.push(job.progress.toFixed(1) + "%");
    }

    if (job.speed) phase.push(job.speed);
    if (job.eta) phase.push("ETA " + job.eta);

    card.phase.textContent = phase.join(" · ");
    card.phase.hidden = !phase.length;

    card.error.textContent = job.error || "";
    card.error.hidden = !job.error;

    const fileSignature = JSON.stringify(job.files);

    if (card.fileSignature !== fileSignature) {
        card.files.replaceChildren();

        for (const file of job.files || []) {
            // The primary output is already linked in the title.
            if (mainFile && file.name === mainFile.name) continue;

            if (file.available && file.url) {
                const link = element("a", "", file.name);

                link.href = file.url;
                link.download = "";

                card.files.append(link);
            } else {
                card.files.append(
                    element(
                        "span",
                        "unavailable",
                        file.name === titleText
                            ? "File no longer available"
                            : file.name + " — no longer available"
                    )
                );
            }
        }

        card.fileSignature = fileSignature;
    }

    card.files.hidden = !card.files.childElementCount;

    const actionSignature =
        job.status + ":" + job.cancel_requested;

    if (card.actionSignature !== actionSignature) {
        card.actions.replaceChildren();

        if (["queued", "running"].includes(job.status)) {
            card.actions.append(
                actionButton(
                    job,
                    "cancel",
                    job.cancel_requested ? "Cancelling..." : "Cancel",
                    job.cancel_requested
                )
            );
        }

        if (["failed", "cancelled"].includes(job.status)) {
            card.actions.append(
                actionButton(job, "retry", "Retry")
            );
        }

        if (terminal) {
            const remove = element("button", "remove-job icon-button");
            remove.type = "button";
            remove.title = "Remove history entry, keeping media files";
            remove.setAttribute("aria-label", remove.title);

            const trash = element("span", "action-glyph icon-trash");
            trash.setAttribute("aria-hidden", "true");
            remove.append(trash);

            remove.addEventListener("click", () => {
                deleteHistory(job, remove);
            });

            card.actions.append(remove);
        }

        card.actionSignature = actionSignature;
    }

    card.actions.hidden = !card.actions.childElementCount;
    card.details.hidden = !job.log_available;

    if (
        card.details.open &&
        job.log_available &&
        (
            job.status === "running" ||
            previousStatus === "running"
        )
    ) {
        loadLog(card);
    }
}


async function deleteHistory(job, button) {
    if (historyBusy) return;

    if (!job && !window.confirm(
        "Clear all download history? Downloaded media files " +
        "and active downloads will not be affected."
    )) return;

    historyBusy = true;
    button.disabled = true;
    message(historyMessage, "");

    try {
        const result = await api(
            job ? jobPath(job) : "/api/jobs/history",
            "DELETE"
        );

        let description =
            `${result.removed} history ${result.removed === 1
                ? "entry" : "entries"} removed.`;

        if (result.log_cleanup_errors) {
            description += " Some diagnostic logs could not be removed.";
        }

        message(
            historyMessage,
            description,
            !!result.log_cleanup_errors
        );

        await refresh();
    } catch (error) {
        message(historyMessage, error.message, true);
    } finally {
        historyBusy = false;
        button.disabled = false;
        await refresh();
    }
}

clearHistory.addEventListener("click", () => {
    deleteHistory(null, clearHistory);
});


function renderJobs(jobs, historyTotal) {
    const active = jobs.filter(job =>
        ["running", "queued"].includes(job.status)
    );

    active.sort((a, b) => {
        if (a.status !== b.status) {
            return a.status === "running" ? -1 : 1;
        }

        return a.created_at.localeCompare(b.created_at);
    });

    const history = jobs.filter(job =>
        !["running", "queued"].includes(job.status)
    );

    const current = new Set(jobs.map(job => job.id));

    for (const [id, card] of cards) {
        if (!current.has(id)) {
            card.root.remove();
            cards.delete(id);
        }
    }

    for (const [list, items] of [
        [activeList, active],
        [historyList, history],
    ]) {
        items.forEach((job, index) => {
            let card = cards.get(job.id);

            if (!card) {
                card = createCard(job);
                cards.set(job.id, card);
            }

            updateCard(card, job);

            const existing = list.children[index];

            if (existing !== card.root) {
                list.insertBefore(card.root, existing || null);
            }
        });
    }

    document.getElementById("active-empty").hidden = !!active.length;
    document.getElementById("history-empty").hidden = !!history.length;

    document.getElementById("active-count").textContent = active.length;
    document.getElementById("history-count").textContent =
        historyTotal > history.length
            ? `${history.length} of ${historyTotal}`
            : history.length;

    clearHistory.disabled = historyBusy || !historyTotal;
}


function scheduleRefresh() {
    clearTimeout(refreshTimer);

    if (!document.hidden) {
        refreshTimer = setTimeout(refresh, POLL_INTERVAL);
    }
}


async function refresh() {
    if (refreshing) return;

    refreshing = true;

    try {
        const result = await api("/api/jobs");

        renderJobs(result.jobs, result.history_total);

        if (result.cookie_health) {
            updateCookieHealth(result.cookie_health);
        }

        if (result.notifications) {
            updateNotificationStatus(result.notifications);
        }

        message(connectionStatus, "");
    } catch (error) {
        message(
            connectionStatus,
            "Unable to refresh jobs: " + error.message,
            true
        );
    } finally {
        refreshing = false;
        scheduleRefresh();
    }
}


form.addEventListener("submit", async event => {
    event.preventDefault();

    submitButton.disabled = true;

    message(formMessage, "");

    try {
        await api("/api/jobs", "POST", {
            url: mediaURL.value.trim(),
            filename: filename.value.trim() || null,
        });

        mediaURL.value = "";
        filename.value = "";

        message(formMessage, "Download added to queue.");

        await refresh();

        mediaURL.focus();
    } catch (error) {
        message(formMessage, error.message, true);
    } finally {
        submitButton.disabled = false;
    }
});


document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
        clearTimeout(refreshTimer);
    } else {
        refresh();
    }
});


// Remove the bookmarklet parameter from the address bar after
// rendering it into the form, without reloading the page.
if (window.location.search) {
    const url = new URL(window.location.href);

    if (url.searchParams.has("url")) {
        url.searchParams.delete("url");
        window.history.replaceState(null, "", url);
    }
}

// Cookie management. File contents are submitted only
// following an explicit user-initiated upload.

const cookieSettings = document.getElementById("cookie-settings");
const cookieServices = document.getElementById("cookie-services");
const cookieMessage = document.getElementById("cookie-message");

let cookieBusy = false;
let cookieSignature = null;


function cookiePath(service) {
    return "/api/cookies/" + encodeURIComponent(service);
}


function renderCookieServices(services, managementAllowed) {
    cookieServices.replaceChildren();

    for (const service of services) {
        const row = element("div", "cookie-service");
        const heading = element("h3", "", service.label);

        const status = element(
            "p",
            "cookie-status" + (service.installed ? " installed" : ""),
            service.installed
                ? "Cookie file installed"
                : "No cookies installed"
        );

        const modified = element(
            "p",
            "job-meta",
            service.modified_at
                ? "Last updated: " + localTime(service.modified_at)
                : "Anonymous downloads enabled."
        );

        const health = service.health || {};

        const healthPanel = element(
            "div",
            "cookie-health-result " + (health.severity || "normal")
        );

        const healthMessage = element(
            "p",
            "cookie-health-message",
            health.message || ""
        );

        healthPanel.append(healthMessage);

        if (health.last_tested_at) {
            healthPanel.append(element(
                "p",
                "job-meta",
                "Last tested: " + localTime(health.last_tested_at)
            ));
        }

        if (health.last_success_at && health.status !== "valid") {
            healthPanel.append(element(
                "p",
                "job-meta",
                "Last successful test: "
                    + localTime(health.last_success_at)
            ));
        }

        if (health.suspended) {
            healthPanel.append(element(
                "p",
                "job-meta",
                "Automatic tests suspended until a successful "
                    + "manual test or container restart."
            ));
        }

        const testActions = element("div", "job-actions");

        if (service.installed) {
            const pending = ["queued", "running"].includes(
                health.test_state
            );

            const test = element(
                "button",
                "cookie-test-button",
                health.test_state === "running"
                    ? "Testing..."
                    : health.test_state === "queued"
                        ? "Test queued"
                        : "Test cookies"
            );

            test.type = "button";
            test.disabled = pending;

            test.addEventListener("click", async () => {
                if (cookieBusy) return;

                cookieBusy = true;
                test.disabled = true;

                try {
                    await api(
                        cookiePath(service.service) + "/test",
                        "POST"
                    );

                    test.textContent = "Test queued";
                    message(
                        cookieMessage,
                        `${service.label}: authentication test queued.`
                    );

                    await refreshCookies();

                } catch (error) {
                    message(cookieMessage, error.message, true);
                    test.disabled = false;

                } finally {
                    cookieBusy = false;
                }
            });

            testActions.append(test);
        }

        if (!managementAllowed) {
            row.append(heading, status, modified);

            if (service.installed) {
                row.append(healthPanel, testActions);
            }

            cookieServices.append(row);
            continue;
        }

        const picker = document.createElement("input");

        picker.type = "file";
        picker.accept = ".txt,text/plain";
        picker.hidden = true;

        const upload = element(
            "button",
            "",
            service.installed
                ? "Replace cookies"
                : "Upload cookies"
        );

        upload.type = "button";

        upload.addEventListener("click", () => picker.click());

        picker.addEventListener("change", async () => {
            const file = picker.files[0];

            if (!file || cookieBusy) return;

            if (file.size > 128 * 1024) {
                message(
                    cookieMessage,
                    "Cookie file exceeds 128 KiB.",
                    true
                );

                picker.value = "";
                return;
            }

            cookieBusy = true;
            upload.disabled = true;

            try {
                const result = await api(
                    cookiePath(service.service),
                    "POST",
                    {content: await file.text()}
                );

                let description = result.changed
                    ? `${service.label}: ${result.accepted} cookies installed.`
                    : `${service.label}: cookies unchanged.`;

                if (result.discarded) {
                    description +=
                        ` ${result.discarded} unrelated cookies discarded.`;
                }

                await refreshCookies();

                message(cookieMessage, description);
            } catch (error) {
                message(cookieMessage, error.message, true);
            } finally {
                cookieBusy = false;
                upload.disabled = false;
                picker.value = "";
            }
        });

        const actions = element("div", "job-actions");
        actions.append(upload, picker);

        if (service.installed) {
            const remove = element("button", "", "Remove");
            remove.type = "button";

            remove.addEventListener("click", async () => {
                if (cookieBusy) return;

                if (!window.confirm(
                    `Remove ${service.label} authentication cookies? The current file will be retained for restoration.`
                )) return;

                cookieBusy = true;
                remove.disabled = true;

                try {
                    await api(
                        cookiePath(service.service),
                        "DELETE"
                    );

                    await refreshCookies();

                    message(
                        cookieMessage,
                        `${service.label} cookies removed.`
                    );
                } catch (error) {
                    message(cookieMessage, error.message, true);
                } finally {
                    cookieBusy = false;
                    remove.disabled = false;
                }
            });

            actions.append(remove);
        }

        if (service.previous_available) {
            const restore = element(
                "button", "", "Restore previous cookies"
            );

            restore.type = "button";

            restore.addEventListener("click", async () => {
                if (cookieBusy) return;

                if (!window.confirm(
                    `Restore previous ${service.label} cookies?`
                )) return;

                cookieBusy = true;
                restore.disabled = true;

                try {
                    await api(
                        cookiePath(service.service) + "/restore",
                        "POST"
                    );

                    await refreshCookies();

                    message(
                        cookieMessage,
                        `${service.label}: previous cookies restored.`
                    );
                } catch (error) {
                    message(cookieMessage, error.message, true);
                } finally {
                    cookieBusy = false;
                    restore.disabled = false;
                }
            });

            actions.append(restore);
        }

        row.append(heading, status, modified);

        if (service.installed) {
            row.append(healthPanel, testActions);
        }

        row.append(actions);

        if (service.previous_available) {
            row.append(element(
                "p",
                "job-meta",
                "Previous version saved: "
                    + localTime(service.previous_modified_at)
            ));
        }

        cookieServices.append(row);
    }
}


function updateCookieHealth(result, force = false) {
    cookieSeverity = result.severity || "normal";
    updateSettingsIndicator();

    if (!cookieSettings.open) return;

    if (!force && (cookieBusy || cookieLoading)) return;

    const signature = JSON.stringify(result);

    if (!force && signature === cookieSignature) return;

    const allowed = result.management_allowed === true;

    document.getElementById(
        "cookie-management-disabled"
    ).hidden = allowed;

    document.getElementById(
        "cookie-management-enabled"
    ).hidden = !allowed;

    document.getElementById(
        "cookie-management-warning"
    ).hidden = !allowed || window.location.protocol === "https:";

    const schedule = result.schedule;

    if (schedule) {
        document.getElementById("cookie-schedule").hidden = false;

        document.getElementById(
            "cookie-schedule-title"
        ).textContent = schedule.enabled
            ? "Automatic testing enabled"
            : "Automatic testing disabled";

        document.getElementById(
            "cookie-schedule-detail"
        ).textContent = schedule.enabled
            ? `Daily at ${schedule.time} · ${schedule.timezone}`
            : "Authentication can still be tested manually.";
    }

    renderCookieServices(result.services, allowed);

    cookieSignature = signature;
}


async function refreshCookies() {
    const result = await api("/api/cookies");
    updateCookieHealth(result, true);
}


const openCookies = document.getElementById("open-cookies");
const closeCookies = document.getElementById("close-cookies");
const doneCookies = document.getElementById("done-cookies");

let cookieLoading = false;


openCookies.addEventListener("click", async () => {
    if (cookieSettings.open) return;

    cookieSettings.showModal();
    selectSettingsTab("cookies");

    if (cookieBusy || cookieLoading) return;

    cookieLoading = true;
    cookieSignature = null;

    for (const id of [
        "cookie-management-disabled",
        "cookie-management-enabled",
        "cookie-management-warning",
    ]) {
        document.getElementById(id).hidden = true;
    }

    cookieServices.replaceChildren(
        element("p", "cookie-loading", "Loading cookie settings...")
    );
    message(cookieMessage, "");

    try {
        await refreshCookies();
    } catch (error) {
        cookieServices.replaceChildren();
        message(cookieMessage, error.message, true);
    } finally {
        cookieLoading = false;
    }
});


closeCookies.addEventListener("click", closeSettings);
doneCookies.addEventListener("click", closeSettings);

cookieSettings.addEventListener("cancel", event => {
    event.preventDefault();
    closeSettings();
});

cookieSettings.addEventListener("close", () => {
    resetNotificationEditor();
    openCookies.focus();
});


// Close on backdrop clicks, but not on dialog padding
// or interactions beginning inside the dialog.
let backdropPointerDown = false;

function outsideCookieDialog(event) {
    const bounds = cookieSettings.getBoundingClientRect();

    return event.target === cookieSettings && (
        event.clientX < bounds.left ||
        event.clientX > bounds.right ||
        event.clientY < bounds.top ||
        event.clientY > bounds.bottom
    );
}

cookieSettings.addEventListener("pointerdown", event => {
    backdropPointerDown = outsideCookieDialog(event);
});

cookieSettings.addEventListener("click", event => {
    if (backdropPointerDown && outsideCookieDialog(event)) {
        closeSettings();
    }

    backdropPointerDown = false;
});


// Settings health and notification configuration.

let cookieSeverity = "normal";
let notificationSeverity = "normal";

function updateSettingsIndicator() {
    const levels = [cookieSeverity, notificationSeverity];

    const severity = levels.includes("error")
        ? "error"
        : levels.includes("warning")
            ? "warning"
            : "normal";

    const indicator = document.getElementById(
        "cookie-health-indicator"
    );

    indicator.hidden = severity === "normal";
    indicator.className = "cookie-health-indicator " + severity;

    const problems = [];

    if (cookieSeverity !== "normal") {
        problems.push("Cookies require attention");
    }

    if (notificationSeverity === "error") {
        problems.push("Notification delivery failed");
    }

    const label = problems.length
        ? "Settings: " + problems.join("; ")
        : "Settings";

    openCookies.title = label;
    openCookies.setAttribute("aria-label", label);
}


const cookiesTab = document.getElementById("cookies-tab");
const notificationsTab = document.getElementById("notifications-tab");

const cookiesPanel = document.getElementById("cookies-panel");
const notificationsPanel = document.getElementById(
    "notifications-panel"
);

const notificationRows = document.getElementById(
    "notification-destinations"
);

const notificationMessage = document.getElementById(
    "notification-message"
);

const addNotification = document.getElementById(
    "add-notification"
);

const saveNotifications = document.getElementById(
    "save-notifications"
);

const testNotification = document.getElementById(
    "test-notification"
);

let notificationSaved = [];
let notificationLoaded = false;
let notificationLoading = false;
let notificationBusy = false;
let notificationGeneration = 0;
let notificationStatus = {};


function selectSettingsTab(name) {
    const cookies = name === "cookies";

    cookiesTab.setAttribute("aria-selected", String(cookies));
    notificationsTab.setAttribute(
        "aria-selected", String(!cookies)
    );

    cookiesTab.tabIndex = cookies ? 0 : -1;
    notificationsTab.tabIndex = cookies ? -1 : 0;

    cookiesPanel.hidden = !cookies;
    notificationsPanel.hidden = cookies;

    if (!cookies) loadNotifications();
}


cookiesTab.addEventListener("click", () => {
    selectSettingsTab("cookies");
});

notificationsTab.addEventListener("click", () => {
    selectSettingsTab("notifications");
});


for (const tab of [cookiesTab, notificationsTab]) {
    tab.addEventListener("keydown", event => {
        let target;

        if (event.key === "Home") {
            target = cookiesTab;
        } else if (event.key === "End") {
            target = notificationsTab;
        } else if (
            event.key === "ArrowLeft" ||
            event.key === "ArrowRight"
        ) {
            target = tab === cookiesTab
                ? notificationsTab
                : cookiesTab;
        } else {
            return;
        }

        event.preventDefault();
        target.click();
        target.focus();
    });
}


function notificationInputs() {
    return Array.from(
        notificationRows.querySelectorAll("input")
    );
}


function editedNotificationURLs() {
    return [...new Set(
        notificationInputs()
            .map(input => input.value.trim())
            .filter(Boolean)
    )];
}


function notificationsDirty() {
    return notificationLoaded &&
        JSON.stringify(editedNotificationURLs()) !==
        JSON.stringify(notificationSaved);
}


function updateNotificationControls() {
    const disabled =
        !notificationLoaded ||
        notificationLoading ||
        notificationBusy;

    const pending = ["queued", "running"].includes(
        notificationStatus.test_state
    );

    const dirty = notificationsDirty();

    addNotification.disabled =
        disabled || notificationInputs().length >= 10;


    saveNotifications.disabled = disabled || !dirty;

    testNotification.disabled =
        disabled ||
        dirty ||
        pending ||
        !notificationStatus.configured;

    testNotification.textContent =
        notificationStatus.test_state === "running"
            ? "Sending..."
            : notificationStatus.test_state === "queued"
                ? "Test queued"
                : "Test notification";

    testNotification.title = dirty
        ? "Save your changes before testing."
        : "Send a test using the saved configuration.";

    for (const input of notificationInputs()) {
        input.readOnly = disabled;
    }

    for (const button of notificationRows.querySelectorAll("button")) {
        button.disabled = disabled;
    }
}


function addNotificationRow(value = "") {
    const row = element("div", "notification-row");
    const input = element("input");
    const remove = element(
        "button", "icon-button notification-remove"
    );

    input.type = "text";
    input.value = value;
    input.placeholder = "Enter an Apprise URL";
    input.maxLength = 4096;
    input.autocomplete = "off";
    input.autocapitalize = "off";
    input.spellcheck = false;
    input.setAttribute("aria-label", "Apprise notification URL");

    input.addEventListener("input", updateNotificationControls);

    remove.type = "button";
    remove.title = "Remove notification destination";
    remove.setAttribute("aria-label", remove.title);

    const trash = element("span", "action-glyph icon-trash");
    trash.setAttribute("aria-hidden", "true");
    remove.append(trash);

    remove.addEventListener("click", () => {
        row.remove();
        updateNotificationControls();
    });

    row.append(input, remove);
    notificationRows.append(row);

    return input;
}


function renderNotificationURLs(urls) {
    notificationRows.replaceChildren();

    for (const url of urls) {
        addNotificationRow(url);
    }

    if (!urls.length) {
        addNotificationRow();
    }

    updateNotificationControls();
}


function updateNotificationStatus(result) {
    // Retain only non-secret delivery status in polling state.
    const {urls, ...status} = result;
    notificationStatus = status;

    notificationSeverity = status.severity || "normal";
    updateSettingsIndicator();

    const panel = document.getElementById("notification-delivery");

    const statusLine = document.getElementById(
        "notification-delivery-status"
    );

    const timeLine = document.getElementById(
        "notification-delivery-time"
    );

    panel.className = "cookie-health-result "
        + notificationSeverity;

    if (!status.configured) {
        statusLine.textContent = "Notifications not configured.";
    } else if (status.test_state === "queued") {
        statusLine.textContent = "Test notification queued.";
    } else if (status.test_state === "running") {
        statusLine.textContent = "Sending test notification...";
    } else if (status.last_status === "sent") {
        statusLine.textContent = "Notification sent successfully.";
    } else if (status.last_status === "failed") {
        statusLine.textContent = "Notification delivery failed.";
    } else {
        statusLine.textContent =
            "Notifications configured. Delivery not yet tested.";
    }

    timeLine.hidden = !status.last_attempt_at;

    timeLine.textContent = status.last_attempt_at
        ? "Last attempt: " + localTime(status.last_attempt_at)
        : "";

    updateNotificationControls();
}


async function loadNotifications() {
    if (notificationLoaded || notificationLoading) return;

    notificationLoading = true;

    const generation = notificationGeneration;

    notificationRows.replaceChildren(
        element("p", "cookie-loading", "Loading notifications...")
    );

    message(notificationMessage, "");

    document.getElementById(
        "notification-http-warning"
    ).hidden = window.location.protocol === "https:";

    updateNotificationControls();

    try {
        const result = await api("/api/notifications");

        if (generation !== notificationGeneration) return;

        notificationSaved = result.urls.slice();
        notificationLoaded = true;

        renderNotificationURLs(notificationSaved);
        updateNotificationStatus(result);

    } catch (error) {
        if (generation !== notificationGeneration) return;

        notificationRows.replaceChildren();
        message(notificationMessage, error.message, true);

    } finally {
        if (generation === notificationGeneration) {
            notificationLoading = false;
            updateNotificationControls();
        }
    }
}


addNotification.addEventListener("click", () => {
    if (notificationInputs().length >= 10) return;

    addNotificationRow().focus();
    updateNotificationControls();
});


saveNotifications.addEventListener("click", async () => {
    if (notificationBusy || !notificationsDirty()) return;

    const urls = editedNotificationURLs();

    notificationBusy = true;
    updateNotificationControls();
    message(notificationMessage, "");

    try {
        const result = await api(
            "/api/notifications",
            "PUT",
            {urls}
        );

        notificationSaved = result.urls.slice();

        renderNotificationURLs(notificationSaved);
        updateNotificationStatus(result);

        message(notificationMessage, "Notification settings saved.");

    } catch (error) {
        message(notificationMessage, error.message, true);

    } finally {
        notificationBusy = false;
        updateNotificationControls();
    }
});


testNotification.addEventListener("click", async () => {
    if (
        notificationBusy ||
        notificationsDirty() ||
        testNotification.disabled
    ) return;

    notificationBusy = true;
    updateNotificationControls();

    try {
        await api("/api/notifications/test", "POST");

        updateNotificationStatus({
            ...notificationStatus,
            test_state: "queued",
        });

        message(notificationMessage, "");

        await refresh();

    } catch (error) {
        message(notificationMessage, error.message, true);

    } finally {
        notificationBusy = false;
        updateNotificationControls();
    }
});


function resetNotificationEditor() {
    notificationGeneration += 1;
    notificationLoaded = false;
    notificationLoading = false;
    notificationSaved = [];

    notificationRows.replaceChildren();

    message(notificationMessage, "");
}


function closeSettings() {
    if (notificationBusy) return;

    if (notificationsDirty() && !window.confirm(
        "Discard unsaved notification settings?"
    )) return;

    cookieSettings.close();
}


refresh();
