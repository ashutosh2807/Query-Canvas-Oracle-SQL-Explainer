/* DATACanvas · schedule builder
   A reusable form for the banking-calendar schedule rules in etl/scheduling.py.
   Used by the workflow Run & schedule dialog and by the job-group editor.
   Exposes window.etlSchedule = { form(config) -> { element, read } } so pages
   can embed it without duplicating the rules. */
(() => {
    "use strict";
    if (window.etlSchedule) return;

    const FREQUENCIES = [
        ["daily", "Daily"], ["weekly", "Weekly"], ["fortnightly", "Fortnightly"], ["monthly", "Monthly"],
        ["quarterly", "Quarterly"], ["half_yearly", "Half yearly"], ["yearly", "Yearly"], ["interval", "Every N days"],
    ];
    const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
    const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const POLICIES = [["skip", "Skip it"], ["next_working_day", "Run on the next working day"], ["previous_working_day", "Run on the previous working day"]];
    const HELP = {
        daily: "Every working day at the start time.",
        weekly: "Banks run weekly jobs on Friday; choose another weekday if needed.",
        fortnightly: "Every other week on the chosen weekday, counted from the first run date.",
        monthly: "Banks use the last day of the month. Pick any date instead, or the last working day.",
        quarterly: "The last day of March, June, September and December.",
        half_yearly: "The last day of March and September.",
        yearly: "The last day of March, the financial year end. Pick any date of any month instead.",
        interval: "A fixed number of days after the first run date.",
    };
    // Frequencies whose calendar date is a period end: closed days then run earlier, as banks do.
    const PERIOD_END = new Set(["monthly", "quarterly", "half_yearly", "yearly"]);
    const bankRule = (frequency) => ({
        daily: { frequency: "daily" },
        weekly: { frequency: "weekly", weekday: 4 },
        fortnightly: { frequency: "fortnightly", weekday: 4, anchor_date: "" },
        interval: { frequency: "interval", interval_days: 1, anchor_date: "" },
        monthly: { frequency: "monthly", month_day: "end", months: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] },
        quarterly: { frequency: "quarterly", month_day: "end", months: [3, 6, 9, 12] },
        half_yearly: { frequency: "half_yearly", month_day: "end", months: [3, 9] },
        yearly: { frequency: "yearly", month_day: "end", months: [3] },
    }[frequency] || { frequency: "daily" });

    const el = (tag, props = {}, ...children) => {
        const node = document.createElement(tag);
        for (const [key, value] of Object.entries(props)) {
            // `dataset` and `list` are read-only properties; they are set through attributes.
            if (key === "dataset") Object.assign(node.dataset, value);
            else if (key === "list") node.setAttribute("list", value);
            else if (key in node && !key.startsWith("aria")) node[key] = value;
            else node.setAttribute(key, value);
        }
        node.append(...children.filter((child) => child !== null && child !== undefined));
        return node;
    };
    const field = (name, control, help) => el("label", { className: "etl-field" }, el("span", {}, name), control, help && el("small", {}, help));
    function select(list, value, onChange) {
        const control = el("select", {});
        for (const [key, label] of list) control.append(el("option", { value: String(key), selected: String(key) === String(value) }, label));
        control.value = String(value ?? "");
        if (onChange) control.addEventListener("change", () => onChange(control.value));
        return control;
    }
    const input = (props, onChange) => {
        const control = el("input", props);
        if (onChange) control.addEventListener("input", () => onChange(control.value));
        return control;
    };
    function toggle(label, checked, onChange, disabled) {
        const control = el("input", { type: "checkbox", checked: Boolean(checked), disabled });
        control.addEventListener("change", () => onChange(control.checked));
        return el("label", { className: "etl-check" }, control, label);
    }
    /** A row of selectable chips; returns the container and reads selection from data-set. */
    function chips(items, selected, onChange) {
        const box = el("div", { className: "etl-chips", role: "group" });
        const chosen = new Set(selected);
        const render = () => {
            box.replaceChildren(...items.map(([key, label]) => {
                const on = chosen.has(Number(key));
                const chip = el("button", { type: "button", className: "etl-chip", "aria-pressed": String(on), dataset: { value: key } }, label);
                chip.addEventListener("click", () => { on ? chosen.delete(Number(key)) : chosen.add(Number(key)); render(); onChange([...chosen].sort()); });
                return chip;
            }));
        };
        render();
        return { element: box, values: () => [...chosen].sort() };
    }

    function todayISO() { return new Date().toISOString().slice(0, 10); }
    // Suggestions only: any IANA zone name is accepted by the server-side validator.
    const ZONES = ["Asia/Kolkata", "Asia/Dubai", "Asia/Singapore", "Asia/Kathmandu", "Asia/Dhaka", "Asia/Karachi", "Asia/Colombo", "Asia/Bangkok", "Asia/Jakarta",
        "Asia/Hong_Kong", "Asia/Shanghai", "Asia/Seoul", "Asia/Tokyo", "Asia/Riyadh", "Asia/Qatar", "Asia/Bahrain", "Asia/Kuwait", "Asia/Muscat", "Asia/Tehran",
        "Asia/Almaty", "Asia/Vladivostok", "Asia/Jerusalem", "Asia/Istanbul", "Europe/London", "Europe/Dublin", "Europe/Paris", "Europe/Berlin", "Europe/Zurich",
        "Europe/Amsterdam", "Europe/Madrid", "Europe/Rome", "Europe/Stockholm", "Europe/Warsaw", "Europe/Athens", "Europe/Moscow", "Africa/Johannesburg",
        "Africa/Lagos", "Africa/Nairobi", "Africa/Casablanca", "America/Toronto", "America/New_York", "America/Chicago", "America/Denver", "America/Phoenix",
        "America/Los_Angeles", "America/Vancouver", "America/Mexico_City", "America/Bogota", "America/Lima", "America/Sao_Paulo", "America/Argentina/Buenos_Aires",
        "America/Santiago", "Australia/Perth", "Australia/Sydney", "Australia/Melbourne", "Australia/Brisbane", "Pacific/Auckland", "Pacific/Fiji", "UTC"];
    let zoneListId = 0;

    /**
     * Build a schedule form. `config` is a stored schedule configuration; when
     * it lacks the new keys (a legacy daily schedule) banking defaults fill in.
     */
    function form(config = {}, { profiles = [], profile = "", onPreview } = {}) {
        const state = {
            time: config.time || "06:00", timezone: config.timezone || "Asia/Kolkata", report_offset: config.report_offset ?? 0,
            rule: { ...(config.rule && config.rule.frequency ? config.rule : bankRule("daily")) },
            day_rules: { weekDays: (config.day_rules?.weekdays ?? [0, 1, 2, 3, 4]), workingSaturday: config.day_rules?.working_saturday ?? true,
                         workingOrds: config.day_rules?.working_saturday_ords ?? [1, 3, 5], whenClosed: config.day_rules?.when_closed || "skip" },
            holiday: { check: config.holiday?.check || false, table: config.holiday?.table || "", dateColumn: config.holiday?.date_column || "HOLIDAY_DATE",
                      descriptionColumn: config.holiday?.description_column || "DESCRIPTION", action: config.holiday?.action || "skip",
                      profile: config.holiday?.profile || "" },
            repeat: { interval: config.repeat?.interval_minutes ?? 0, until: config.repeat?.until || "20:00" },
            retry: { attempts: config.retry?.attempts ?? 1, interval: config.retry?.interval_minutes ?? 5 },
        };
        const touched = { whenClosed: Boolean(config.day_rules?.when_closed) };

        const box = el("div", { className: "etl-schedule-form" });
        const feedback = el("p", { className: "etl-feedback", role: "status", hidden: true });
        const previewBox = el("div", { className: "etl-schedule-preview", hidden: true });

        function section(title, help, ...body) {
            return el("fieldset", { className: "etl-schedule-section" }, el("legend", {}, title), help && el("p", { className: "etl-schedule-help" }, help), ...body);
        }

        // ---- When: the frequency and its date ------------------------------------
        const ruleBox = el("div", { className: "etl-schedule-rule" });
        const frequency = select(FREQUENCIES, state.rule.frequency, (value) => {
            state.rule = bankRule(value);
            // Period ends run earlier when closed; plain daily jobs simply skip closed days.
            if (!touched.whenClosed) {
                state.day_rules.whenClosed = PERIOD_END.has(value) && state.rule.month_day === "end" ? "previous_working_day" : "skip";
                whenClosed.value = state.day_rules.whenClosed;
            }
            renderRule(); renderDays?.();
        });
        const frequencyHelp = el("small", {}, HELP[state.rule.frequency]);
        const monthDayList = [["end", "Last day of the month"], ["start", "1st day of the month"], ["last_working_day", "Last working day"],
                              ["first_working_day", "First working day"], ["nth_weekday", "A weekday, such as the last Friday"], ...Array.from({ length: 31 }, (_, i) => [i + 1, `Day ${i + 1}`])];
        const positionList = [[1, "first"], [2, "second"], [3, "third"], [4, "fourth"], [5, "fifth"], [-1, "last"]];

        function renderRule() {
            frequencyHelp.textContent = HELP[state.rule.frequency];
            ruleBox.replaceChildren();
            const freq = state.rule.frequency;
            if (freq === "weekly" || freq === "fortnightly") {
                ruleBox.append(field("Run day", select(WEEKDAYS.map((name, i) => [i, name]), state.rule.weekday ?? 4, (v) => { state.rule.weekday = Number(v); })));
            }
            if (freq === "fortnightly" || freq === "interval") {
                ruleBox.append(field("First run date", input({ type: "date", value: state.rule.anchor_date || todayISO(), required: true }, (v) => { state.rule.anchor_date = v; }),
                    "The two-week cycle (or the day count) starts from this date."));
            }
            if (freq === "interval") {
                ruleBox.append(field("Days between runs", input({ type: "number", min: 1, max: 3650, step: 1, value: state.rule.interval_days ?? 1, required: true }, (v) => { state.rule.interval_days = Number(v); })));
            }
            if (PERIOD_END.has(freq)) {
                ruleBox.append(field("Day of the month", select(monthDayList, state.rule.month_day ?? "end", (v) => {
                    state.rule.month_day = v === "nth_weekday" ? "nth_weekday" : (v === "end" || v === "start" || v.includes("working")) ? v : Number(v);
                    if (state.rule.month_day === "nth_weekday" && !state.rule.nth_weekday) state.rule.nth_weekday = { index: 1, weekday: 4 };
                    renderRule();
                })));
                if (state.rule.month_day === "nth_weekday") {
                    ruleBox.append(el("div", { className: "etl-field-pair" },
                        field("Which week", select(positionList, state.rule.nth_weekday?.index ?? 1, (v) => { state.rule.nth_weekday.index = Number(v); })),
                        field("Weekday", select(WEEKDAYS.map((name, i) => [i, name]), state.rule.nth_weekday?.weekday ?? 4, (v) => { state.rule.nth_weekday.weekday = Number(v); }))));
                }
                const monthChips = chips(MONTHS.map((name, i) => [i + 1, name]), state.rule.months || [], (values) => { state.rule.months = values; });
                ruleBox.append(field("Months", monthChips.element, "Choose at least one month."));
            }
        }
        renderRule();

        // ---- Which days ------------------------------------------------------------
        const daysBox = el("div", { className: "etl-schedule-days" });
        let whenClosed;
        function renderDays() {
            daysBox.replaceChildren();
            const weekdayChips = chips([0, 1, 2, 3, 4].map((i) => [i, WEEKDAYS[i].slice(0, 3)]), state.day_rules.weekDays, (values) => { state.day_rules.weekDays = values; });
            const saturdayChips = chips([[1, "1st"], [2, "2nd"], [3, "3rd"], [4, "4th"], [5, "5th"]], state.day_rules.workingOrds, (values) => { state.day_rules.workingOrds = values; });
            const everySaturday = toggle("Run on every Saturday", state.day_rules.weekDays.includes(5), (on) => {
                state.day_rules.weekDays = on ? [...new Set([...state.day_rules.weekDays, 5])] : state.day_rules.weekDays.filter((d) => d !== 5);
            });
            const sunday = toggle("Run on Sunday", state.day_rules.weekDays.includes(6), (on) => {
                state.day_rules.weekDays = on ? [...new Set([...state.day_rules.weekDays, 6])] : state.day_rules.weekDays.filter((d) => d !== 6);
            });
            const working = toggle("Run on working Saturdays", state.day_rules.workingSaturday, (on) => { state.day_rules.workingSaturday = on; }, false);
            whenClosed = select(POLICIES, state.day_rules.whenClosed, (v) => { state.day_rules.whenClosed = v; touched.whenClosed = true; });
            daysBox.append(
                el("div", { className: "etl-field" }, el("span", {}, "Weekdays"), weekdayChips.element),
                el("div", { className: "etl-check-row" }, everySaturday, sunday, working),
                el("div", { className: `etl-field${state.day_rules.workingSaturday ? "" : " etl-muted"}` }, el("span", {}, "Working Saturdays of the month"), saturdayChips.element),
                field("When the date is a closed day", whenClosed, "A closed day is a weekday you did not choose, or a non-working Saturday."),
            );
        }
        renderDays();

        // ---- Holidays ---------------------------------------------------------------
        const holidayBox = el("div", { className: "etl-schedule-holiday" });
        const holidayOn = toggle("Do not run on holidays", state.holiday.check, (on) => { state.holiday.check = on; renderHoliday(); });
        function renderHoliday() {
            holidayBox.replaceChildren();
            if (!state.holiday.check) { holidayBox.hidden = true; return; }
            holidayBox.hidden = false;
            const profileList = [["", "Use the job's own Oracle connection"], ...profiles.map((p) => [p, p])];
            holidayBox.append(
                field("Holiday table in the database", input({ value: state.holiday.table, placeholder: "REPORTING.HOLIDAY_MASTER", required: true }, (v) => { state.holiday.table = v; })),
                el("div", { className: "etl-field-pair" },
                    field("Holiday date column", input({ value: state.holiday.dateColumn, required: true }, (v) => { state.holiday.dateColumn = v; })),
                    field("Holiday description column", input({ value: state.holiday.descriptionColumn }, (v) => { state.holiday.descriptionColumn = v; }))),
                field("Oracle connection that can read it", select(profileList, state.holiday.profile || profile || "", (v) => { state.holiday.profile = v; }),
                    "The worker reads this table once a day and keeps a copy, so pages never wait on Oracle."),
                field("When the date is a holiday", select(POLICIES, state.holiday.action, (v) => { state.holiday.action = v; })),
            );
        }
        renderHoliday();

        // ---- Start, repeats, retries --------------------------------------------------
        const clock = input({ type: "time", value: state.time, required: true }, (v) => { state.time = v; });
        const zoneList = `etlTimezones${++zoneListId}`;
        const zone = input({ value: state.timezone, required: true, list: zoneList }, (v) => { state.timezone = v; });
        const offset = input({ type: "number", value: state.report_offset, step: 1, min: -366, max: 366, required: true }, (v) => { state.report_offset = Number(v); });
        const repeatEvery = input({ type: "number", value: state.repeat.interval, min: 0, max: 1440, step: 5 }, (v) => { state.repeat.interval = Number(v); });
        const repeatUntil = input({ type: "time", value: state.repeat.until }, (v) => { state.repeat.until = v; });
        const untilField = field("Until this time", repeatUntil);
        untilField.hidden = !state.repeat.interval;
        const tries = input({ type: "number", value: state.retry.attempts, min: 1, max: 10, step: 1 }, (v) => { state.retry.attempts = Number(v); });
        const retryAfter = input({ type: "number", value: state.retry.interval, min: 1, max: 1440, step: 1 }, (v) => { state.retry.interval = Number(v); });
        const retryNote = el("small", {}, "After the last try the job is marked as needing a manual run.");

        box.append(
            section("When", null, el("div", { className: "etl-field" }, el("span", {}, "How often"), frequency, frequencyHelp), ruleBox),
            section("Which days it may run", null, daysBox),
            section("Holidays", "The holiday table needs a date column; a description column names the holiday on the calendar.", el("div", { className: "etl-schedule-toggle" }, holidayOn), holidayBox),
            section("Start time", null,
                el("div", { className: "etl-field-pair" }, field("Local start time", clock), field("Time zone", zone, "For example Asia/Kolkata.")),
                field("Report date offset (days)", offset, "Use −1 when the job processes the previous business day.")),
            section("Repeat during the day", "Leave the interval at 0 to run once a day at the start time.",
                el("div", { className: "etl-field-pair" },
                    field("Repeat every (minutes)", repeatEvery), untilField)),
            section("If the job fails", null,
                el("div", { className: "etl-field-pair" },
                    field("Tries", tries, "1 means no automatic retry."), field("Minutes between tries", retryAfter)),
                el("div", { className: "etl-field" }, retryNote)),
            feedback, previewBox,
            el("datalist", { id: zoneList }, ...ZONES.map((name) => el("option", { value: name }))),
        );
        const previewButton = el("button", { type: "button", className: "button button-small button-outline" }, "Preview the next runs");
        previewButton.addEventListener("click", async () => {
            const payload = read();
            previewButton.disabled = true;
            try {
                const result = await (onPreview || defaultPreview)(payload);
                renderPreview(result);
                showFeedback("");
            } catch (error) { showFeedback(error.message, true); }
            finally { previewButton.disabled = false; }
        });
        box.append(el("div", { className: "etl-inline" }, previewButton, el("span", { className: "etl-schedule-description" })));
        const description = box.querySelector(".etl-schedule-description");

        function showFeedback(message, error = false) {
            feedback.textContent = message;
            feedback.hidden = !message;
            feedback.dataset.error = String(error);
        }

        async function defaultPreview(payload) {
            const root = document.querySelector("[data-etl]");
            const base = root?.dataset.base || "/flow-manager/";
            const response = await fetch(`${base}api/schedules/preview/`, {
                method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": root?.dataset.csrf || "" },
                body: JSON.stringify(payload),
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.error || `Preview failed (${response.status}).`);
            return data;
        }

        function renderPreview(result) {
            previewBox.hidden = false;
            description.textContent = result.description || "";
            const table = el("table", { className: "etl-table etl-preview-table" });
            table.append(el("thead", {}, el("tr", {}, ...["Run date", "Day", "Report date", "Note"].map((h) => el("th", { scope: "col" }, h)))));
            const body = el("tbody", {});
            for (const row of result.occurrences) {
                const date = new Date(row.local_date + "T00:00:00");
                const label = `${date.toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" })} ${row.local_time}`;
                body.append(el("tr", { "data-kind": row.kind }, el("td", {}, label), el("td", {}, row.weekday), el("td", {}, row.report_date),
                    el("td", {}, row.holiday ? `Holiday: ${row.holiday}` : row.reason || "")));
            }
            table.append(body);
            previewBox.replaceChildren(el("h4", {}, "Next runs"), table, result.warning ? el("p", { className: "etl-feedback", "data-error": "true" }, result.warning) : null);
        }

        function read() {
            return {
                time: state.time, timezone: state.timezone, report_offset: state.report_offset,
                rule: cleanRule(state.rule), day_rules: {
                    weekdays: state.day_rules.weekDays, working_saturday: state.day_rules.workingSaturday,
                    working_saturday_ords: state.day_rules.workingOrds, when_closed: state.day_rules.whenClosed,
                },
                holiday: state.holiday.check ? {
                    check: true, table: state.holiday.table, date_column: state.holiday.dateColumn,
                    description_column: state.holiday.descriptionColumn, action: state.holiday.action, profile: state.holiday.profile,
                } : { check: false },
                repeat: { interval_minutes: state.repeat.interval, until: state.repeat.until },
                retry: { attempts: state.retry.attempts, interval_minutes: state.retry.interval },
            };
        }
        const cleanRule = (rule) => {
            const out = { frequency: rule.frequency };
            for (const key of ["weekday", "anchor_date", "interval_days", "month_day", "months", "nth_weekday"]) if (rule[key] !== undefined && rule[key] !== "") out[key] = rule[key];
            return out;
        };
        const validate = () => {
            for (const control of box.querySelectorAll("input, select")) {
                if (control.closest("[hidden]")) continue;
                if (!control.reportValidity()) return false;
            }
            return true;
        };
        repeatEvery.addEventListener("input", () => { untilField.hidden = !Number(repeatEvery.value); });
        // Draw once the helpers exist, so the user sees where the job will run before saving.
        window.setTimeout(() => previewButton.click(), 0);
        return { element: box, read, validate, refresh: () => previewButton.click() };
    }

    window.etlSchedule = { form, FREQUENCIES, WEEKDAYS, MONTHS, POLICIES };
})();
