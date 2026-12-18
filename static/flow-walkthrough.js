(() => {
    const button = document.getElementById("walkthrough-copy-sql");
    const sql = document.getElementById("walkthrough-example-sql");
    const status = document.getElementById("walkthrough-copy-status");
    if (!button || !sql || !status) return;

    button.hidden = false;
    button.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(sql.textContent);
            status.textContent = "SQL copied.";
        } catch {
            const selection = window.getSelection();
            if (!selection) return;
            const range = document.createRange();
            range.selectNodeContents(sql);
            selection.removeAllRanges();
            selection.addRange(range);
            status.textContent = "SQL selected. Press Ctrl+C or Command+C to copy.";
        }
    });
})();
