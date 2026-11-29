(() => {
  const prompt = document.getElementById("local-agent-prompt");
  const copy = document.getElementById("copy-agent-prompt");
  const status = document.getElementById("copy-agent-status");
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(prompt.value);
      status.textContent = "복사했어요. 내 컴퓨터의 AI 에이전트에 붙여 넣으세요.";
    } catch {
      prompt.focus();
      prompt.select();
      status.textContent = "선택한 글을 복사해 붙여 넣으세요.";
    }
  });

  const ready = fetch("./__DEMO_MANIFEST__").then((res) => {
    if (!res.ok) throw new Error("샘플 사진 목록을 읽지 못했습니다.");
    return res.json();
  });
  let sample = [];
  let job;
  const image = async (uri) => {
    const img = new Image();
    img.src = uri;
    await img.decode();
    return img;
  };
  const thumbnail = (id) => {
    const item = sample.find((photo) => photo.id === id);
    return item ? "./" + item.file : "";
  };

  function draw(context, photo, shot, title, cover) {
    const { width, height } = context.canvas;
    context.fillStyle = "#24392f";
    context.fillRect(0, 0, width, height);
    const area = { x: 325, y: 34, w: 598, h: 472 };
    const scale = Math.min(area.w / photo.naturalWidth, area.h / photo.naturalHeight);
    const w = photo.naturalWidth * scale, h = photo.naturalHeight * scale;
    context.drawImage(photo, area.x + (area.w - w) / 2, area.y + (area.h - h) / 2, w, h);
    context.fillStyle = "#e5edab";
    context.font = "600 18px system-ui";
    context.fillText("Memory Reel", 42, 55);
    context.fillStyle = "#fffef5";
    context.font = cover ? "750 38px system-ui" : "700 44px system-ui";
    if (cover) {
      const lines = [];
      let line = "";
      for (const char of title) {
        if (line && context.measureText(line + char).width > 275) {
          lines.push(line);
          line = "";
        }
        line += char;
      }
      if (line) lines.push(line);
      lines.slice(0, 5).forEach((text, i) => context.fillText(text, 42, 200 + i * 45));
    } else {
      context.fillText(shot.day.slice(0, 4), 42, 222);
      context.fillStyle = "#dce8bd";
      context.font = "600 25px system-ui";
      context.fillText(shot.day.slice(5).replace("-", "."), 42, 266);
    }
  }

  async function render(settings, shots) {
    if (typeof MediaRecorder === "undefined" || !HTMLCanvasElement.prototype.captureStream) {
      throw new Error("현재 브라우저에서 영상을 저장할 수 없습니다. Chrome 등 지원되는 브라우저에서 열어 주세요.");
    }
    const canvas = document.createElement("canvas");
    canvas.width = 960;
    canvas.height = 540;
    const context = canvas.getContext("2d", { alpha: false });
    const photos = await Promise.all(shots.map((shot) => image(thumbnail(shot.id))));
    const title = settings.title.trim().slice(0, 55) || "우리의 앨범";
    const seconds = Number(settings.seconds);
    if (!Number.isFinite(seconds) || seconds < 1.5 || seconds > 8) throw new Error("사진당 시간을 확인해 주세요.");
    const mimeType = ["video/mp4;codecs=avc1.42001f", "video/mp4", "video/webm;codecs=vp8", "video/webm"]
      .find((type) => MediaRecorder.isTypeSupported(type));
    if (!mimeType) throw new Error("현재 브라우저에 영상 저장 형식이 없습니다.");
    draw(context, photos[0], shots[0], title, true);
    const stream = canvas.captureStream(24);
    try {
      const recorder = new MediaRecorder(stream, { mimeType, videoBitsPerSecond: 2400000 });
      const chunks = [];
      const recorded = new Promise((resolve, reject) => {
        recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
        recorder.onerror = () => reject(new Error("영상을 저장하지 못했습니다."));
        recorder.onstop = () => {
          if (!chunks.length) {
            reject(new Error("영상이 비었습니다. 이 탭을 띄운 상태로 다시 만들어 주세요."));
            return;
          }
          const blob = new Blob(chunks, { type: recorder.mimeType });
          resolve({ url: URL.createObjectURL(blob), extension: recorder.mimeType.includes("mp4") ? "mp4" : "webm" });
        };
      });
      const coverTime = 2.5;
      const duration = coverTime + seconds * shots.length;
      const started = performance.now();
      recorder.start();
      draw(context, photos[0], shots[0], title, true);
      stream.getVideoTracks()[0].requestFrame?.();
      const tick = (now) => {
        if (recorder.state !== "recording") return;
        const elapsed = (now - started) / 1000;
        if (elapsed >= duration) {
          recorder.stop();
          return;
        }
        const cover = elapsed < coverTime;
        const index = cover ? 0 : Math.min(shots.length - 1, Math.floor((elapsed - coverTime) / seconds));
        draw(context, photos[index], shots[index], title, cover);
        requestAnimationFrame(tick);
      };
      requestAnimationFrame(tick);
      return { ...await recorded, photos: shots.length, duration };
    } finally {
      for (const track of stream.getTracks()) track.stop();
    }
  }

  async function read(path, data) {
    sample = await ready;
    const route = new URL(path, location.href);
    const q = route.searchParams;
    if (route.pathname === "/api/workspace" && data === undefined) {
      return { sources: [], demoCount: sample.length, demoTags: ["가족", "소율", "엄마", "아빠"],
        demoYears: [...new Set(sample.map((p) => p.day.slice(0, 4)))].sort().reverse(), tags: [], years: [] };
    }
    if (route.pathname === "/api/photos" && data === undefined) {
      const needle = (q.get("q") || "").normalize("NFC").toLowerCase();
      const items = sample.filter((item) => (!q.get("tag") || item.tags.includes(q.get("tag")))
        && (!q.get("year") || item.day.startsWith(q.get("year")))
        && (!needle || (item.title + " " + item.tags.join(" ")).normalize("NFC").toLowerCase().includes(needle)));
      items.sort((a, b) => (q.get("sort") === "oldest" ? 1 : -1) * a.day.localeCompare(b.day));
      return { total: items.length, items: items.map((item) => ({ ...item, thumbnail: thumbnail(item.id) })) };
    }
    if (route.pathname === "/api/render" && data) {
      const shots = sample.filter((item) => data.ids.includes(item.id)).sort((a, b) => a.day.localeCompare(b.day));
      if (!shots.length) throw new Error("사진을 한 장 이상 골라 주세요.");
      if (job?.state === "running") throw new Error("만드는 중인 영상이 있습니다.");
      if (job?.url) URL.revokeObjectURL(job.url);
      const current = { id: crypto.randomUUID(), state: "running" };
      job = current;
      render(data.settings, shots)
        .then((result) => Object.assign(current, result, { state: "done" }))
        .catch((error) => Object.assign(current, { state: "error", error: error.message }));
      return { id: current.id };
    }
    if (job && route.pathname === "/api/job/" + job.id && data === undefined) return { ...job };
    throw new Error("이 기능은 내 컴퓨터에서 실행하는 Memory Reel에서 사용할 수 있습니다.");
  }
  window.MemoryReelDemo = { read, thumbnail };
})();
