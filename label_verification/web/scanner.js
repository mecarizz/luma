document.addEventListener("DOMContentLoaded", () => {
  const token = new URLSearchParams(location.search).get("token") || "";
  const video = document.getElementById("camera");
  const startButton = document.getElementById("startCamera");
  const stopButton = document.getElementById("stopCamera");
  const statusElement = document.getElementById("scanStatus");
  const manualForm = document.getElementById("manualForm");
  const manualInput = document.getElementById("manualCode");
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d", { willReadFrequently: true });
  let stream = null;
  let scanning = false;
  let decoding = false;
  let submitting = false;
  let lastCode = "";
  let lastScanAt = 0;
  let barcodeDetector = null;
  let reader = null;

  if ("BarcodeDetector" in window) {
    try {
      barcodeDetector = new BarcodeDetector({
        formats: ["code_128", "code_39", "ean_13", "ean_8", "upc_a", "upc_e", "qr_code"],
      });
    } catch (error) {
      console.info("Native barcode detector unavailable; using ZXing.", error);
    }
  }
  if (window.ZXing) {
    const hints = new Map();
    hints.set(ZXing.DecodeHintType.POSSIBLE_FORMATS, [
      ZXing.BarcodeFormat.CODE_128,
      ZXing.BarcodeFormat.CODE_39,
      ZXing.BarcodeFormat.EAN_13,
      ZXing.BarcodeFormat.EAN_8,
      ZXing.BarcodeFormat.UPC_A,
      ZXing.BarcodeFormat.UPC_E,
      ZXing.BarcodeFormat.QR_CODE,
    ]);
    reader = new ZXing.MultiFormatReader();
    reader.setHints(hints);
  }

  function showStatus(message, kind) {
    statusElement.textContent = message;
    statusElement.className = `status ${kind || ""}`;
  }

  function beep(kind) {
    try {
      const audio = new AudioContext();
      const oscillator = audio.createOscillator();
      const gain = audio.createGain();
      oscillator.frequency.value = kind === "verified" ? 880 : 280;
      gain.gain.value = 0.06;
      oscillator.connect(gain);
      gain.connect(audio.destination);
      oscillator.start();
      oscillator.stop(audio.currentTime + 0.12);
      oscillator.onended = () => audio.close();
    } catch (error) {
      console.info("Audio feedback unavailable.", error);
    }
  }

  async function request(path, options = {}) {
    const response = await fetch(path, {
      cache: "no-store",
      ...options,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(options.headers || {}),
      },
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.error || `Server returned ${response.status}.`);
    }
    return data;
  }

  function addCell(row, value, className) {
    const cell = document.createElement("td");
    cell.textContent = value;
    if (className) cell.className = className;
    row.appendChild(cell);
  }

  function renderState(state) {
    document.getElementById("verifiedCount").textContent = state.verified_count;
    document.getElementById("pendingCount").textContent = state.not_verified_count;
    document.getElementById("duplicateCount").textContent = state.duplicate_count;
    document.getElementById("unexpectedCount").textContent = state.unexpected_count;

    const body = document.getElementById("expectedRows");
    body.replaceChildren();
    for (const reference of state.expected) {
      const row = document.createElement("tr");
      const label = reference.status === "verified" ? "Verified" : "Not verified";
      addCell(row, label, `pill ${reference.status}`);
      addCell(row, reference.order_number || "—");
      addCell(row, reference.package_id || "—");
      addCell(row, reference.seller_id || "—");
      addCell(row, reference.customer_name || "—");
      addCell(row, String(reference.scans));
      body.appendChild(row);
    }

    const unexpectedList = document.getElementById("unexpectedRows");
    unexpectedList.replaceChildren();
    for (const event of [...state.recent_unexpected].reverse()) {
      const item = document.createElement("li");
      item.textContent = `${event.code} · ${event.message}`;
      unexpectedList.appendChild(item);
    }
  }

  async function refreshState() {
    try {
      renderState(await request("/api/state"));
    } catch (error) {
      showStatus(`Connection error: ${error.message}`, "error");
    }
  }

  async function submitCode(rawCode) {
    const code = String(rawCode || "").trim();
    if (!code || submitting) return;
    const now = Date.now();
    if (code === lastCode && now - lastScanAt < 1500) return;
    lastCode = code;
    lastScanAt = now;
    submitting = true;
    try {
      const result = await request("/api/scan", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code }),
      });
      renderState(result.state);
      showStatus(`${result.message} ${code}`, result.status);
      beep(result.status);
    } catch (error) {
      showStatus(`Scan was not saved: ${error.message}`, "error");
      beep("error");
    } finally {
      submitting = false;
    }
  }

  async function decodeFrame() {
    if (!scanning || decoding || submitting) {
      if (scanning) setTimeout(decodeFrame, 100);
      return;
    }
    if (!video.videoWidth || video.paused) {
      setTimeout(decodeFrame, 100);
      return;
    }
    decoding = true;
    try {
      let code = "";
      if (barcodeDetector) {
        try {
          const found = await barcodeDetector.detect(video);
          if (found.length) code = found[0].rawValue || "";
        } catch (error) {
          console.info("Native barcode detection failed for this frame.", error);
        }
      }
      if (!code && reader) {
        const width = Math.min(video.videoWidth, 1100);
        const scale = width / video.videoWidth;
        const height = Math.round(video.videoHeight * scale);
        if (canvas.width !== width || canvas.height !== height) {
          canvas.width = width;
          canvas.height = height;
        }
        context.drawImage(video, 0, 0, width, height);
        try {
          const luminance = new ZXing.HTMLCanvasElementLuminanceSource(canvas);
          const bitmap = new ZXing.BinaryBitmap(
            new ZXing.GlobalHistogramBinarizer(luminance),
          );
          const result = reader.decodeWithState(bitmap);
          if (result) code = result.getText();
        } catch (_error) {
          // A frame without a barcode is the normal case.
        }
      }
      if (code) {
        if (reader) reader.reset();
        await submitCode(code);
      }
    } finally {
      decoding = false;
      if (scanning) setTimeout(decodeFrame, 90);
    }
  }

  async function startCamera() {
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      showStatus("Camera access requires HTTPS. Install Luma's local certificate first.", "error");
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: false,
        video: {
          facingMode: { ideal: "environment" },
          width: { ideal: 1280 },
          height: { ideal: 720 },
        },
      });
      video.srcObject = stream;
      await video.play();
      scanning = true;
      startButton.disabled = true;
      stopButton.disabled = false;
      showStatus("Camera active. Center the label barcode in the view.", "verified");
      decodeFrame();
    } catch (error) {
      const message = error.name === "NotAllowedError"
        ? "Camera permission denied. Allow camera access in browser settings."
        : `Could not start camera: ${error.message}`;
      showStatus(message, "error");
    }
  }

  function stopCamera() {
    scanning = false;
    if (stream) {
      for (const track of stream.getTracks()) track.stop();
    }
    stream = null;
    video.srcObject = null;
    startButton.disabled = false;
    stopButton.disabled = true;
  }

  startButton.addEventListener("click", startCamera);
  stopButton.addEventListener("click", stopCamera);
  manualForm.addEventListener("submit", (event) => {
    event.preventDefault();
    submitCode(manualInput.value);
    manualInput.value = "";
  });
  window.addEventListener("pagehide", stopCamera);

  refreshState();
  window.setInterval(refreshState, 1200);
});
