const browserSelect = document.getElementById("browser");
chrome.storage.local.get("browser").then(({browser}) => {
  browserSelect.value = browser || "auto";
});
browserSelect.addEventListener("change", async () => {
  await chrome.storage.local.set({browser: browserSelect.value});
  document.getElementById("status").textContent = "Saved for this browser profile.";
});
