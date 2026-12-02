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

refresh();



// Cookie management. File contents are submitted only
// following an explicit user-initiated upload.

const cookieSettings = document.getElementById("cookie-settings");
const cookieServices = document.getElementById("cookie-services");
const cookieMessage = document.getElementById("cookie-message");

let cookieBusy = false;


function cookiePath(service) {
    return "/api/cookies/" + encodeURIComponent(service);
}


function renderCookieServices(services) {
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

        row.append(heading, status, modified, actions);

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


async function refreshCookies() {
    const result = await api("/api/cookies");
    renderCookieServices(result.services);
}


const openCookies = document.getElementById("open-cookies");
const closeCookies = document.getElementById("close-cookies");
const doneCookies = document.getElementById("done-cookies");

let cookieLoading = false;


openCookies.addEventListener("click", async () => {
    if (cookieSettings.open) return;

    cookieSettings.showModal();

    if (cookieBusy || cookieLoading) return;

    cookieLoading = true;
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


closeCookies.addEventListener("click", () => {
    cookieSettings.close();
});


doneCookies.addEventListener("click", () => {
    cookieSettings.close();
});


cookieSettings.addEventListener("close", () => {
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
        cookieSettings.close();
    }

    backdropPointerDown = false;
});
