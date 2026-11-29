const showcase = document.querySelector("[data-share-demo]");
const video = showcase.querySelector("video");
const expiry = Number(new URLSearchParams(location.search).get("until"));
const editor = showcase.querySelector("[data-example-editor]");
const viewer = showcase.querySelector("[data-example-viewer]");

showcase.querySelector("[data-share-display]").addEventListener("click", () => {
  video.loop = true;
  video.play().catch(() => {});
  if (document.fullscreenEnabled && video.requestFullscreen) video.requestFullscreen().catch(() => {});
  else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();
});

if (Number.isSafeInteger(expiry) && expiry > 0) {
  editor.hidden = true;
  viewer.hidden = false;
  const remaining = viewer.querySelector("[data-example-time]");
  function updateTime() {
    const seconds = Math.max(0, expiry - Math.floor(Date.now() / 1000));
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor(seconds / 3600) % 24;
    const minutes = Math.floor(seconds / 60) % 60;
    if (seconds === 0) {
      remaining.textContent = "샘플 열람 기간이 끝났어요.";
      video.pause();
      showcase.querySelector(".share-player").hidden = true;
      return false;
    }
    const parts = [days && days + "일", hours && hours + "시간", minutes && minutes + "분"].filter(Boolean);
    remaining.textContent = "예시 열람 시간 " + (parts.join(" ") || seconds + "초") + " 남음";
    return true;
  }
  if (updateTime()) {
    const timer = setInterval(() => { if (!updateTime()) clearInterval(timer); }, 1000);
  }
} else {
  const input = editor.querySelector("[data-example-link]");
  const feedback = editor.querySelector("[data-copy-feedback]");
  editor.querySelector("[data-example-make]").addEventListener("click", () => {
    const url = new URL("/demo/share", location.origin);
    const duration = Number(editor.querySelector("[data-example-duration]").value);
    url.searchParams.set("until", String(Math.floor(Date.now() / 1000) + duration));
    input.value = url.href;
    editor.querySelector("[data-example-open]").href = url.href;
    editor.querySelector("[data-example-result]").hidden = false;
    feedback.textContent = "";
  });
  editor.querySelector("[data-example-copy]").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(input.value);
      feedback.textContent = "샘플 링크를 복사했어요.";
    } catch {
      input.select();
      feedback.textContent = "선택한 링크를 복사해 주세요.";
    }
  });
}
