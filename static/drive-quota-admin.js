(() => {
    "use strict";

    function initializeQuota() {
        const bytes = document.querySelector("[data-quota-limit]");
        if (!bytes) return;

        const gibibyte = 1024 ** 3;
        const mebibyte = 1024 ** 2;
        const presets = [0, 1, 2, 5, 10, 25, 50, 100, 250, 500];
        const controls = document.createElement("div");
        controls.className = "drive-quota-controls";
        controls.innerHTML = `
            <label class="drive-quota-slider-label" for="driveQuotaSlider">Quick storage limit</label>
            <div class="drive-quota-slider">
                <input id="driveQuotaSlider" type="range" min="0" max="9" step="1" list="driveQuotaStops" aria-describedby="driveQuotaUnits">
                <datalist id="driveQuotaStops"></datalist>
                <div class="drive-quota-ticks" aria-hidden="true"></div>
            </div>
            <output id="driveQuotaUnits" for="driveQuotaSlider"></output>
            <div class="drive-quota-custom">
                <label for="driveQuotaAmount">Custom amount</label>
                <input id="driveQuotaAmount" type="number" min="0" step="any" inputmode="decimal">
                <select aria-label="Storage units" id="driveQuotaUnit">
                    <option value="gib">GiB</option>
                    <option value="mib">MiB</option>
                </select>
                <button type="button" class="button" id="applyDriveQuota">Set limit</button>
            </div>
        `;
        const mount = document.querySelector("[data-quota-controls]");
        if (mount) mount.append(controls);
        else bytes.before(controls);

        const slider = controls.querySelector("#driveQuotaSlider");
        const ticks = controls.querySelector(".drive-quota-ticks");
        const stops = controls.querySelector("#driveQuotaStops");
        const amount = controls.querySelector("#driveQuotaAmount");
        const unit = controls.querySelector("#driveQuotaUnit");
        const units = controls.querySelector("#driveQuotaUnits");
        const formatter = new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 });
        const unitSize = () => unit.value === "gib" ? gibibyte : mebibyte;

        const choosePreset = (index) => {
            bytes.value = String(presets[index] * gibibyte);
            bytes.dispatchEvent(new Event("input", { bubbles: true }));
        };

        presets.forEach((size, index) => {
            stops.append(new Option(String(size), String(index)));
            const tick = document.createElement("span");
            tick.textContent = size;
            ticks.append(tick);
        });

        const syncFields = () => {
            const raw = bytes.valueAsNumber;
            const size = raw / gibibyte;
            const index = presets.findIndex((preset) => preset >= size);
            slider.value = index === -1 ? String(presets.length - 1) : String(index);
            slider.setAttribute("aria-valuetext", `${presets[slider.value]} GiB preset`);
            units.value = Number.isFinite(raw)
                ? `Current limit: ${formatter.format(raw / unitSize())} ${unit.value === "gib" ? "GiB" : "MiB"}`
                : "Enter a storage limit.";
            amount.value = Number.isFinite(raw) ? String(raw / unitSize()) : "";
            amount.setCustomValidity("");
        };

        function applyAmount() {
            const raw = Math.round(amount.valueAsNumber * unitSize());
            const max = Number(bytes.max || Number.MAX_SAFE_INTEGER);
            amount.setCustomValidity(amount.value !== "" && Number.isSafeInteger(raw) && raw <= max
                ? "" : "Enter a valid storage limit or use the exact bytes field.");
            if (!amount.reportValidity()) return;
            bytes.value = String(raw);
            bytes.dispatchEvent(new Event("input", { bubbles: true }));
        }

        slider.addEventListener("input", () => choosePreset(Number(slider.value)));
        unit.addEventListener("change", syncFields);
        amount.addEventListener("input", () => amount.setCustomValidity(""));
        amount.addEventListener("keydown", (event) => {
            if (event.key === "Enter") {
                event.preventDefault();
                applyAmount();
            }
        });
        controls.querySelector("#applyDriveQuota").addEventListener("click", applyAmount);
        bytes.addEventListener("input", syncFields);
        syncFields();
    }

    document.addEventListener("DOMContentLoaded", initializeQuota);
})();
