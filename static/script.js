/**
 * ===================================================================
 * EDITMEDIA PRO - WEB APP JAVASCRIPT ENGINE (STANDARD BROWSER)
 * ===================================================================
 */

document.addEventListener("DOMContentLoaded", () => {
  // 1. Initialize Telegram WebApp SDK (Only for styling if opened within TG browser)
  const tg = window.Telegram?.WebApp;
  if (tg) {
    try {
      tg.ready();
      tg.expand();
      tg.setHeaderColor("#151821");
      tg.setBackgroundColor("#0c0d12");
    } catch (e) {
      console.warn("Telegram WebApp initialization notice:", e);
    }
  }

  // Application Global State
  const appState = {
    user: {
      name: "Guest Creator",
      username: "@creator",
      id: null,
      credits: null, // Starts as null / "..." until fetched from /api/get_user
      referrals: 0,
      is_banned: false
    },
    cloudFile: null,
    editFile: null,
    editImgElement: null,
    pdfFile: null,
    editNaturalWidth: 0,
    editNaturalHeight: 0,
    editAspectRatio: 1,
    activeEditSubtab: "compress",
    
    // File Output State Managers
    processedImgUrl: null,
    processedImgDataUrl: null,
    processedImgName: null,
    currentPdf: null,
    currentPdfName: null
  };

  // Memory-safe ObjectURL manager (prevents browser RAM leaks)
  const managedObjectUrls = {};
  function revokeManagedUrl(key) {
    if (managedObjectUrls[key]) {
      URL.revokeObjectURL(managedObjectUrls[key]);
      delete managedObjectUrls[key];
    }
  }
  function createManagedUrl(key, blobOrFile) {
    revokeManagedUrl(key);
    const url = URL.createObjectURL(blobOrFile);
    managedObjectUrls[key] = url;
    return url;
  }

  // ===================================================================
  // SECTION A: USER INITIALIZATION (URL PARAMS + TELEGRAM FALLBACK)
  // ===================================================================
  function showAuthRequiredScreen() {
    if (document.getElementById("auth-required-modal")) return;
    const modalHtml = `
      <div id="auth-required-modal" style="position:fixed;inset:0;z-index:99998;background:rgba(10,12,18,0.96);backdrop-filter:blur(10px);display:flex;align-items:center;justify-content:center;padding:20px;">
        <div style="background:#171a24;border:1px solid rgba(10,132,255,0.4);border-radius:18px;max-width:340px;width:100%;padding:28px 22px;text-align:center;box-shadow:0 0 30px rgba(10,132,255,0.25);">
          <div style="font-size:42px;margin-bottom:12px;">🔐</div>
          <h2 style="color:#ffffff;font-size:19px;margin:0 0 10px 0;">Telegram Access Required</h2>
          <p style="color:#9aa0b4;font-size:13px;line-height:1.5;margin:0;">Please launch EditMedia Pro directly from the official Telegram Bot to verify your account and unlock all tools.</p>
        </div>
      </div>`;
    document.body.insertAdjacentHTML("beforeend", modalHtml);
  }

  function initUserData() {
    const urlParams = new URLSearchParams(window.location.search);
    const urlUserId = urlParams.get('user_id') || (window.Telegram?.WebApp?.initDataUnsafe?.user?.id ? String(window.Telegram.WebApp.initDataUnsafe.user.id) : null);
    const urlName = urlParams.get('name');
    const urlUsername = urlParams.get('username');

    const tgUser = tg?.initDataUnsafe?.user;

    // Default to Telegram info if valid numeric ID exists
    if (tgUser && tgUser.id && /^\d+$/.test(String(tgUser.id))) {
      appState.user.name = tgUser.first_name + (tgUser.last_name ? " " + tgUser.last_name : "");
      appState.user.username = tgUser.username ? `@${tgUser.username}` : "@user";
      appState.user.id = String(tgUser.id);
    }

    // Prioritize Standard Web Browser URL Parameters if numeric
    if (urlUserId && /^\d+$/.test(String(urlUserId).trim())) {
      appState.user.id = String(urlUserId).trim();
    }
    if (urlName) appState.user.name = urlName;
    if (urlUsername) {
      appState.user.username = urlUsername.startsWith('@') ? urlUsername : `@${urlUsername}`;
    }

    // Block direct guest access without a verified Telegram User ID
    if (!appState.user.id) {
      showAuthRequiredScreen();
      return;
    }

    // Populate initial text in DOM
    const firstName = appState.user.name.split(" ")[0] || "Creator";
    const welcomeEl = document.getElementById("welcome-user-name");
    if (welcomeEl) welcomeEl.textContent = firstName;

    const fullNameEl = document.getElementById("user-full-name");
    if (fullNameEl) fullNameEl.textContent = appState.user.name;

    const usernameEl = document.getElementById("user-username");
    if (usernameEl) usernameEl.textContent = appState.user.username;

    const tgIdEl = document.getElementById("user-telegram-id");
    if (tgIdEl) tgIdEl.textContent = appState.user.id;

    // Generate Beautiful Avatar via UI Avatars API based on the user's name
    const avatarWrap = document.getElementById("user-avatar-wrap");
    if (avatarWrap) {
      const safeName = encodeURIComponent(appState.user.name || "User");
      const avatarUrl = `https://ui-avatars.com/api/?name=${safeName}&background=random&color=fff`;
      avatarWrap.innerHTML = `<img src="${avatarUrl}" alt="Avatar" />`;
    }

    // Fetch live user credits from backend Firebase collection
    fetchUserCredits();
  }

  function showBannedScreen() {
    if (document.getElementById("banned-user-modal")) return;
    const modalHtml = `
      <div id="banned-user-modal" style="position:fixed;inset:0;z-index:99999;background:rgba(10,12,18,0.96);backdrop-filter:blur(10px);display:flex;align-items:center;justify-content:center;padding:20px;">
        <div style="background:#171a24;border:1px solid rgba(255,69,58,0.45);border-radius:18px;max-width:340px;width:100%;padding:28px 22px;text-align:center;box-shadow:0 0 30px rgba(255,69,58,0.25);">
          <div style="font-size:44px;margin-bottom:12px;">⛔</div>
          <h2 style="color:#ff453a;font-size:19px;margin:0 0 10px 0;">Account Suspended</h2>
          <p style="color:#9aa0b4;font-size:13px;line-height:1.5;margin:0;">You have been banned from using EditMedia Pro. Contact support if you think this is a mistake.</p>
        </div>
      </div>`;
    document.body.insertAdjacentHTML("beforeend", modalHtml);
  }

  async function fetchUserCredits() {
    try {
      const response = await fetch(`/api/get_user?user_id=${encodeURIComponent(appState.user.id)}`);
      if (response.ok) {
        const data = await response.json();
        appState.user.credits = typeof data.credits === "number" ? data.credits : 0;
        appState.user.referrals = typeof data.referrals === "number" ? data.referrals : 0;
        appState.user.is_banned = Boolean(data.is_banned);

        if (appState.user.is_banned) {
          showBannedScreen();
          return;
        }

        if (data.name && data.name !== "" && !new URLSearchParams(window.location.search).get('name')) {
          appState.user.name = data.name;
          const welcomeEl = document.getElementById("welcome-user-name");
          if (welcomeEl) welcomeEl.textContent = data.name.split(" ")[0];
          const fullNameEl = document.getElementById("user-full-name");
          if (fullNameEl) fullNameEl.textContent = data.name;
        }

        updateCreditsDOM();
      }
    } catch (err) {
      console.warn("Unable to fetch live credits from server:", err);
    }
  }

  function updateCreditsDOM() {
    const displayVal = appState.user.credits !== null ? appState.user.credits : "...";
    const navCredit = document.getElementById("nav-credit-count");
    if (navCredit) navCredit.textContent = displayVal;

    const cardCredit = document.getElementById("card-credit-count");
    if (cardCredit) cardCredit.textContent = displayVal;

    const cardRef = document.getElementById("card-referral-count");
    if (cardRef) cardRef.textContent = appState.user.referrals;
  }

  async function triggerDeductCredit() {
    try {
      const response = await fetch("/api/deduct_credit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: appState.user.id })
      });
      const data = await response.json().catch(() => ({}));

      if (response.ok && data.success) {
        if (typeof data.credits === "number") {
          appState.user.credits = data.credits;
          updateCreditsDOM();
        }
        return true;
      }

      if (typeof data.credits === "number") {
        appState.user.credits = data.credits;
        updateCreditsDOM();
      }

      const errText = (data.error || "Unable to verify credits.").toLowerCase();
      if (errText.includes("suspended") || errText.includes("banned")) {
        appState.user.is_banned = true;
        showBannedScreen();
      } else {
        showTgAlert(`⚠️ ${data.error || "Insufficient Credits! Please refer friends to earn more."}`);
      }
      return false;
    } catch (err) {
      console.warn("Deduct credit network error:", err);
      showTgAlert("⚠️ Server connection failed. Please check your internet and try again.");
      return false;
    }
  }

  function checkCreditsAvailable() {
    if (!appState.user.id) {
      showAuthRequiredScreen();
      return false;
    }
    if (appState.user.is_banned) {
      showBannedScreen();
      return false;
    }
    if (appState.user.credits === null) {
      showTgAlert("⏳ Loading your credit balance. Please wait a second and try again.");
      fetchUserCredits();
      return false;
    }
    if (appState.user.credits < 1) {
      showTgAlert("⚠️ Insufficient Credits! You have 0 credits remaining. Please refer friends using your bot link to earn free credits!");
      return false;
    }
    return true;
  }

  initUserData();

  // ===================================================================
  // SECTION B: FORCE JOIN MEMBERSHIP VERIFICATION
  // ===================================================================
  const fjModal = document.getElementById("force-join-modal");
  const fjContainer = document.getElementById("fj-channels-container");
  const fjStatus = document.getElementById("fj-status");
  
  const currentUserId = appState.user.id;

  let pollInterval = null;
  let isChecking = false;
  let isVerified = false;

  async function checkMembership() {
    if (isChecking || isVerified || !currentUserId) return;
    isChecking = true;

    try {
      const response = await fetch("/api/check_membership", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ user_id: currentUserId })
      });

      const data = await response.json();
      const unjoined = data.channels || data.unjoined || [];

      if (unjoined.length === 0) {
        isVerified = true;
        if (pollInterval) clearInterval(pollInterval);

        if (fjStatus) {
          fjStatus.innerHTML = `<span>✅ Access Granted!</span>`;
          fjStatus.classList.add("success");
        }
        if (fjContainer) fjContainer.innerHTML = "";

        if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");

        setTimeout(() => {
          if (fjModal) {
            fjModal.classList.add("fade-out");
            setTimeout(() => {
              fjModal.style.display = "none";
            }, 400);
          }
        }, 800);
      } else {
        if (fjModal) fjModal.style.display = "flex";
        if (fjStatus) {
          fjStatus.innerHTML = `<i class="fa-solid fa-circle-notch fa-spin"></i> <span>Checking membership...</span>`;
          fjStatus.classList.remove("success");
        }

        const unjoinedIds = new Set(unjoined.map((ch) => ch.id));

        if (fjContainer) {
          fjContainer.querySelectorAll(".fj-btn").forEach((btn) => {
            if (!unjoinedIds.has(btn.dataset.channelId)) {
              btn.remove();
            }
          });

          unjoined.forEach((ch) => {
            if (!fjContainer.querySelector(`[data-channel-id="${ch.id}"]`)) {
              const btn = document.createElement("a");
              btn.href = ch.url;
              btn.className = "fj-btn";
              btn.dataset.channelId = ch.id;
              btn.innerHTML = `<i class="fa-brands fa-telegram"></i> Join ${ch.name}`;

              btn.addEventListener("click", (e) => {
                e.preventDefault();
                if (tg?.openTelegramLink) {
                  tg.openTelegramLink(ch.url);
                } else {
                  window.open(ch.url, "_blank");
                }
              });
              fjContainer.appendChild(btn);
            }
          });
        }
      }
    } catch (err) {
      console.warn("Force join verification error:", err);
    } finally {
      isChecking = false;
    }
  }

  if (currentUserId) {
    checkMembership();
    window.addEventListener("focus", checkMembership);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") checkMembership();
    });
    pollInterval = setInterval(checkMembership, 3500);
  } else {
    showAuthRequiredScreen();
  }

  // ===================================================================
  // SECTION C: BOTTOM NAVIGATION SWITCHER
  // ===================================================================
  const navTabs = document.querySelectorAll(".nav-tab-item");
  const pages = {
    home: document.getElementById("page-home"),
    cloud: document.getElementById("page-cloud"),
    edit: document.getElementById("page-edit"),
    pdf: document.getElementById("page-pdf")
  };

  navTabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      const targetPage = tab.dataset.tab;
      navTabs.forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");

      Object.keys(pages).forEach((k) => {
        if (pages[k]) pages[k].classList.remove("active");
      });
      if (pages[targetPage]) {
        pages[targetPage].classList.add("active");
        const viewport = document.querySelector(".pages-viewport");
        if (viewport) viewport.scrollTop = 0;
      }

      if (tg?.HapticFeedback) tg.HapticFeedback.selectionChanged();
    });
  });

  // ===================================================================
  // SECTION D: HOME PAGE - IMAGE METADATA INSPECTOR
  // ===================================================================
  const inspectorDropzone = document.getElementById("inspector-dropzone");
  const inspectorFileInput = document.getElementById("inspector-file-input");
  const inspectorDropPrompt = document.getElementById("inspector-drop-prompt");
  const inspectorResultView = document.getElementById("inspector-result-view");
  const inspectorPreviewImg = document.getElementById("inspector-preview-img");
  const btnClearInspector = document.getElementById("btn-clear-inspector");

  const metaName = document.getElementById("meta-name");
  const metaSize = document.getElementById("meta-size");
  const metaDims = document.getElementById("meta-dims");
  const metaFormat = document.getElementById("meta-format");
  const metaAspect = document.getElementById("meta-aspect");

  if (inspectorDropzone && inspectorFileInput) {
    inspectorDropzone.addEventListener("click", (e) => {
      if (e.target !== btnClearInspector && !btnClearInspector?.contains(e.target)) {
        inspectorFileInput.click();
      }
    });

    ["dragenter", "dragover"].forEach((eventName) => {
      inspectorDropzone.addEventListener(eventName, (e) => {
        e.preventDefault();
        inspectorDropzone.classList.add("drag-hover");
      });
    });

    ["dragleave", "drop"].forEach((eventName) => {
      inspectorDropzone.addEventListener(eventName, (e) => {
        e.preventDefault();
        inspectorDropzone.classList.remove("drag-hover");
      });
    });

    inspectorDropzone.addEventListener("drop", (e) => {
      const files = e.dataTransfer?.files;
      if (files && files.length > 0) {
        inspectImage(files[0]);
      }
    });

    inspectorFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length) {
        inspectImage(e.target.files[0]);
      }
    });
  }

  function inspectImage(file) {
    if (!file.type.startsWith("image/")) {
      showTgAlert("Please select a valid image file!");
      return;
    }

    const objectUrl = createManagedUrl("inspector", file);
    const img = new Image();

    img.onload = () => {
      metaName.textContent = file.name;
      metaSize.textContent = formatBytes(file.size);
      metaDims.textContent = `${img.naturalWidth} × ${img.naturalHeight} px`;

      let formatExt = "IMG";
      if (file.type && file.type.includes("/")) {
        formatExt = file.type.split("/")[1].toUpperCase();
      } else {
        const ext = file.name.split(".").pop();
        if (ext) formatExt = ext.toUpperCase();
      }
      if (formatExt === "JPEG") formatExt = "JPG";
      metaFormat.textContent = formatExt;

      const gcdVal = gcd(img.naturalWidth, img.naturalHeight);
      const aspectW = Math.round(img.naturalWidth / gcdVal);
      const aspectH = Math.round(img.naturalHeight / gcdVal);
      const ratioFloat = (img.naturalWidth / img.naturalHeight).toFixed(2);
      metaAspect.textContent = `${aspectW}:${aspectH} (${ratioFloat})`;

      inspectorPreviewImg.src = objectUrl;
      inspectorDropPrompt.style.display = "none";
      inspectorResultView.style.display = "flex";
      btnClearInspector.style.display = "flex";

      if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    };

    img.onerror = () => {
      showTgAlert("Could not read image dimensions.");
    };

    img.src = objectUrl;
  }

  if (btnClearInspector) {
    btnClearInspector.addEventListener("click", (e) => {
      e.stopPropagation();
      revokeManagedUrl("inspector");
      inspectorFileInput.value = "";
      inspectorPreviewImg.src = "";
      inspectorDropPrompt.style.display = "block";
      inspectorResultView.style.display = "none";
      btnClearInspector.style.display = "none";
    });
  }

  // ===================================================================
  // SECTION E: CLOUD PAGE (CLOUDINARY CDN)
  // ===================================================================
  const cloudUploadBox = document.getElementById("cloud-upload-box");
  const cloudFileInput = document.getElementById("cloud-file-input");
  const cloudPlaceholder = document.getElementById("cloud-placeholder");
  const cloudPreviewWrapper = document.getElementById("cloud-preview-wrapper");
  const cloudPreviewImg = document.getElementById("cloud-preview-img");
  const btnCloudRemove = document.getElementById("btn-cloud-remove");
  const btnGenerateLink = document.getElementById("btn-generate-link");
  const cloudResultContainer = document.getElementById("cloud-result-container");
  const cloudOutputUrl = document.getElementById("cloud-output-url");
  const btnCloudCopy = document.getElementById("btn-cloud-copy");
  const btnCloudOpen = document.getElementById("btn-cloud-open");

  if (cloudUploadBox && cloudFileInput) {
    cloudUploadBox.addEventListener("click", () => {
      if (!appState.cloudFile) cloudFileInput.click();
    });

    cloudFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length) {
        appState.cloudFile = e.target.files[0];
        cloudPreviewImg.src = createManagedUrl("cloud", appState.cloudFile);
        cloudPlaceholder.style.display = "none";
        cloudPreviewWrapper.style.display = "flex";
        cloudResultContainer.style.display = "none";
      }
    });
  }

  if (btnCloudRemove) {
    btnCloudRemove.addEventListener("click", (e) => {
      e.stopPropagation();
      revokeManagedUrl("cloud");
      appState.cloudFile = null;
      cloudFileInput.value = "";
      cloudPlaceholder.style.display = "flex";
      cloudPreviewWrapper.style.display = "none";
      cloudResultContainer.style.display = "none";
    });
  }

  function preCompressImageForCloud(file) {
    return new Promise((resolve) => {
      const img = new Image();
      const objectUrl = URL.createObjectURL(file);
      img.onload = () => {
        URL.revokeObjectURL(objectUrl);
        let w = img.naturalWidth;
        let h = img.naturalHeight;
        const maxDimension = 1920;

        if (w > maxDimension || h > maxDimension) {
          if (w > h) {
            h = Math.round((h * maxDimension) / w);
            w = maxDimension;
          } else {
            w = Math.round((w * maxDimension) / h);
            h = maxDimension;
          }
        }

        const canvas = document.createElement("canvas");
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, 0, 0, w, h);

        canvas.toBlob((blob) => {
          resolve(blob || file);
        }, "image/jpeg", 0.85);
      };
      img.onerror = () => {
        URL.revokeObjectURL(objectUrl);
        resolve(file);
      };
      img.src = objectUrl;
    });
  }

  if (btnGenerateLink) {
    btnGenerateLink.addEventListener("click", async () => {
      if (!appState.cloudFile) {
        showTgAlert("Please select an image first!");
        return;
      }

      showLoader(true, "Optimizing & uploading asset to Cloudinary CDN...");
      try {
        const uploadBlob = await preCompressImageForCloud(appState.cloudFile);
        const formData = new FormData();
        const fileName = (appState.cloudFile.name.substring(0, appState.cloudFile.name.lastIndexOf('.')) || "upload") + ".jpg";
        formData.append("file", uploadBlob, fileName);
        formData.append("user_id", appState.user.id);

        const response = await fetch("/api/upload", {
          method: "POST",
          body: formData
        });

        const data = await response.json();
        if (!response.ok) {
          throw new Error(data.error || "Cloudinary upload failed");
        }

        cloudOutputUrl.value = data.url;
        btnCloudOpen.href = data.url;
        cloudResultContainer.style.display = "flex";

        if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      } catch (err) {
        showTgAlert(`Upload Error: ${err.message}`);
      } finally {
        showLoader(false);
      }
    });
  }

  if (btnCloudCopy) {
    btnCloudCopy.addEventListener("click", () => {
      if (cloudOutputUrl.value) {
        navigator.clipboard.writeText(cloudOutputUrl.value);
        btnCloudCopy.innerHTML = `<i class="fa-solid fa-check"></i> Copied!`;
        setTimeout(() => {
          btnCloudCopy.innerHTML = `<i class="fa-regular fa-copy"></i> Copy`;
        }, 1800);
        if (tg?.HapticFeedback) tg.HapticFeedback.selectionChanged();
      }
    });
  }

  // ===================================================================
  // SECTION F: EDIT STUDIO (100% CLIENT-SIDE CANVAS ENGINE)
  // ===================================================================
  const editUploadBox = document.getElementById("edit-upload-box");
  const editFileInput = document.getElementById("edit-file-input");
  const editPlaceholder = document.getElementById("edit-placeholder");
  const editPreviewWrapper = document.getElementById("edit-preview-wrapper");
  const editPreviewImg = document.getElementById("edit-preview-img");
  const btnEditRemove = document.getElementById("btn-edit-remove");
  const btnProcessImage = document.getElementById("btn-process-image");
  const editResultContainer = document.getElementById("edit-result-container");

  const resCardCompress = document.getElementById("res-card-compress");
  const resCardResize = document.getElementById("res-card-resize");
  const resCardConvert = document.getElementById("res-card-convert");

  const baBeforeSize = document.getElementById("ba-before-size");
  const baAfterSize = document.getElementById("ba-after-size");
  const baSavedBadge = document.getElementById("ba-saved-badge");

  const resizeBeforeDims = document.getElementById("resize-before-dims");
  const resizeAfterDims = document.getElementById("resize-after-dims");
  const resizeSizeBadge = document.getElementById("resize-size-badge");

  const convertBeforeFmt = document.getElementById("convert-before-fmt");
  const convertAfterFmt = document.getElementById("convert-after-fmt");
  const convertSizeBadge = document.getElementById("convert-size-badge");

  const btnDownloadProcessed = document.getElementById("btn-download-processed");
  const subtabBtns = document.querySelectorAll(".subtab-btn");
  const subtabPanels = {
    compress: document.getElementById("panel-compress"),
    resize: document.getElementById("panel-resize"),
    convert: document.getElementById("panel-convert")
  };

  const compressSlider = document.getElementById("compress-quality-slider");
  const compressDisplay = document.getElementById("compress-val-display");
  const resizeW = document.getElementById("resize-input-w");
  const resizeH = document.getElementById("resize-input-h");
  const resizeLock = document.getElementById("resize-ratio-lock");

  let originalUploadedFile = null;
  const btnUndoReset = document.getElementById("btn-undo-reset");

  // 1. PROCESSED IMAGE DYNAMIC DOWNLOADER
  if (btnDownloadProcessed) {
    btnDownloadProcessed.addEventListener("click", (e) => {
      e.preventDefault();
      if (appState.processedImgUrl && appState.processedImgName) {
        triggerDownload(appState.processedImgUrl, appState.processedImgDataUrl, appState.processedImgName);
      } else {
        showTgAlert("No processed image available to download.");
      }
    });
  }

  if (editUploadBox && editFileInput) {
    editUploadBox.addEventListener("click", () => {
      if (!appState.editFile) editFileInput.click();
    });

    editFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length) {
        const file = e.target.files[0];
        originalUploadedFile = file;
        appState.editFile = file;

        const img = new Image();
        const objectUrl = createManagedUrl("editPreview", file);
        img.onload = () => {
          appState.editImgElement = img;
          appState.editNaturalWidth = img.naturalWidth;
          appState.editNaturalHeight = img.naturalHeight;
          appState.editAspectRatio = img.naturalWidth / img.naturalHeight;

          if (resizeW) resizeW.value = img.naturalWidth;
          if (resizeH) resizeH.value = img.naturalHeight;
        };
        img.src = objectUrl;

        editPreviewImg.src = objectUrl;
        editPlaceholder.style.display = "none";
        editPreviewWrapper.style.display = "flex";
        editResultContainer.style.display = "none";
      }
    });
  }

  if (btnUndoReset) {
    btnUndoReset.addEventListener("click", () => {
      if (!originalUploadedFile) {
        showTgAlert("Please choose an image to edit first!");
        return;
      }

      appState.editFile = originalUploadedFile;
      appState.processedImgUrl = null;
      appState.processedImgDataUrl = null;
      appState.processedImgName = null;

      revokeManagedUrl("editProcessed");
      const objectUrl = createManagedUrl("editPreview", originalUploadedFile);
      editPreviewImg.src = objectUrl;

      if (resizeW) resizeW.value = appState.editNaturalWidth;
      if (resizeH) resizeH.value = appState.editNaturalHeight;

      editResultContainer.style.display = "none";
      if (resCardCompress) resCardCompress.style.display = "none";
      if (resCardResize) resCardResize.style.display = "none";
      if (resCardConvert) resCardConvert.style.display = "none";

      if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
    });
  }

  if (btnEditRemove) {
    btnEditRemove.addEventListener("click", (e) => {
      e.stopPropagation();
      originalUploadedFile = null;
      appState.editFile = null;
      appState.editImgElement = null;
      appState.processedImgUrl = null;
      appState.processedImgDataUrl = null;
      appState.processedImgName = null;
      
      revokeManagedUrl("editPreview");
      revokeManagedUrl("editProcessed");
      editFileInput.value = "";
      editPlaceholder.style.display = "flex";
      editPreviewWrapper.style.display = "none";
      editResultContainer.style.display = "none";
    });
  }

  subtabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      subtabBtns.forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      appState.activeEditSubtab = btn.dataset.subtab;

      Object.keys(subtabPanels).forEach((k) => {
        if (subtabPanels[k]) subtabPanels[k].classList.remove("active");
      });
      if (subtabPanels[appState.activeEditSubtab]) {
        subtabPanels[appState.activeEditSubtab].classList.add("active");
      }

      editResultContainer.style.display = "none";
      if (tg?.HapticFeedback) tg.HapticFeedback.selectionChanged();
    });
  });

  if (compressSlider && compressDisplay) {
    compressSlider.addEventListener("input", (e) => {
      compressDisplay.textContent = `${e.target.value}%`;
    });
  }

  document.querySelectorAll("[data-preset]").forEach((pill) => {
    pill.addEventListener("click", () => {
      document.querySelectorAll("[data-preset]").forEach((p) => p.classList.remove("active"));
      pill.classList.add("active");
      if (compressSlider) compressSlider.value = pill.dataset.preset;
      if (compressDisplay) compressDisplay.textContent = `${pill.dataset.preset}%`;
    });
  });

  if (resizeW && resizeH && resizeLock) {
    resizeW.addEventListener("input", () => {
      if (resizeLock.checked && appState.editAspectRatio) {
        resizeH.value = Math.round(resizeW.value / appState.editAspectRatio);
      }
    });

    resizeH.addEventListener("input", () => {
      if (resizeLock.checked && appState.editAspectRatio) {
        resizeW.value = Math.round(resizeH.value * appState.editAspectRatio);
      }
    });
  }

  document.querySelectorAll("[data-res]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const [w, h] = btn.dataset.res.split("x");
      if (resizeW) resizeW.value = w;
      if (resizeH) resizeH.value = h;
    });
  });

  if (btnProcessImage) {
    btnProcessImage.addEventListener("click", async () => {
      if (!appState.editFile) {
        showTgAlert("Please choose an image to edit first!");
        return;
      }

      if (!checkCreditsAvailable()) return;

      const activeTab = appState.activeEditSubtab;
      let targetW = appState.editNaturalWidth;
      let targetH = appState.editNaturalHeight;

      if (activeTab === "resize") {
        targetW = parseInt(resizeW?.value, 10);
        targetH = parseInt(resizeH?.value, 10);

        if (!targetW || !targetH || targetW <= 0 || targetH <= 0 || isNaN(targetW) || isNaN(targetH)) {
          showTgAlert("❌ Invalid dimensions! Both Width and Height must be greater than 0 pixels.");
          return;
        }
      }

      let mimeType = "image/jpeg";
      let targetExt = "jpg";
      let quality = 0.85;
      let origFormat = "JPG";

      if (appState.editFile.type && appState.editFile.type.includes("/")) {
        origFormat = appState.editFile.type.split("/")[1].toUpperCase();
        if (origFormat === "JPEG") origFormat = "JPG";
      }

      if (activeTab === "compress") {
        mimeType = "image/jpeg";
        targetExt = "jpg";
        const sliderVal = compressSlider ? parseInt(compressSlider.value, 10) : 75;
        quality = Math.max(0.05, Math.min(1.0, sliderVal / 100));
      } else if (activeTab === "convert") {
        const selectedFormat = document.querySelector('input[name="target-format"]:checked')?.value || "jpeg";
        if (selectedFormat === "png") {
          mimeType = "image/png";
          targetExt = "png";
          quality = 1.0;
        } else if (selectedFormat === "webp") {
          mimeType = "image/webp";
          targetExt = "webp";
          quality = 0.85;
        } else {
          mimeType = "image/jpeg";
          targetExt = "jpg";
          quality = 0.85;
        }
      } else {
        mimeType = "image/jpeg";
        targetExt = "jpg";
        quality = 0.90;
      }

      showLoader(true, "Processing image instantly...");

      try {
        const img = new Image();
        const objectUrl = URL.createObjectURL(appState.editFile);

        img.onload = () => {
          URL.revokeObjectURL(objectUrl);

          const canvas = document.createElement("canvas");
          canvas.width = targetW;
          canvas.height = targetH;
          const ctx = canvas.getContext("2d");

          if (mimeType === "image/jpeg") {
            ctx.fillStyle = "#FFFFFF";
            ctx.fillRect(0, 0, targetW, targetH);
          }

          ctx.imageSmoothingEnabled = true;
          ctx.imageSmoothingQuality = "high";
          ctx.drawImage(img, 0, 0, targetW, targetH);

          const processedDataUrl = canvas.toDataURL(mimeType, quality);

          canvas.toBlob(async (blob) => {
            if (!blob) {
              showLoader(false);
              showTgAlert("Processing error: Canvas failed to export image blob.");
              return;
            }

            const deducted = await triggerDeductCredit();
            if (!deducted) {
              showLoader(false);
              return;
            }

            appState.processedImgDataUrl = processedDataUrl;
            const processedUrl = createManagedUrl("editProcessed", blob);
            appState.processedImgUrl = processedUrl;
            editPreviewImg.src = processedUrl;

            const origSize = appState.editFile.size;
            const processedSize = blob.size;

            if (resCardCompress) resCardCompress.style.display = "none";
            if (resCardResize) resCardResize.style.display = "none";
            if (resCardConvert) resCardConvert.style.display = "none";

            const cleanName = appState.editFile.name.substring(0, appState.editFile.name.lastIndexOf('.')) || "image";

            if (activeTab === "compress") {
              if (baBeforeSize) baBeforeSize.textContent = formatBytes(origSize);
              if (baAfterSize) baAfterSize.textContent = formatBytes(processedSize);
              const savedPercent = Math.round(((origSize - processedSize) / origSize) * 100);
              if (baSavedBadge) {
                if (savedPercent > 0) {
                  baSavedBadge.textContent = `Saved ${savedPercent}%`;
                  baSavedBadge.style.color = "var(--accent-green)";
                } else {
                  baSavedBadge.textContent = "Optimized";
                  baSavedBadge.style.color = "var(--accent-cyan)";
                }
              }
              if (resCardCompress) resCardCompress.style.display = "flex";
              appState.processedImgName = `${cleanName}-compressed.${targetExt}`;
              
            } else if (activeTab === "resize") {
              if (resizeBeforeDims) resizeBeforeDims.textContent = `${appState.editNaturalWidth} × ${appState.editNaturalHeight}`;
              if (resizeAfterDims) resizeAfterDims.textContent = `${targetW} × ${targetH}`;
              if (resizeSizeBadge) resizeSizeBadge.textContent = formatBytes(processedSize);
              if (resCardResize) resCardResize.style.display = "flex";
              appState.processedImgName = `${cleanName}-${targetW}x${targetH}.${targetExt}`;
              
            } else if (activeTab === "convert") {
              if (convertBeforeFmt) convertBeforeFmt.textContent = origFormat;
              if (convertAfterFmt) convertAfterFmt.textContent = targetExt.toUpperCase();
              if (convertSizeBadge) convertSizeBadge.textContent = formatBytes(processedSize);
              if (resCardConvert) resCardConvert.style.display = "flex";
              appState.processedImgName = `${cleanName}-converted.${targetExt}`;
            }

            editResultContainer.style.display = "flex";


            showLoader(false);
            if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
          }, mimeType, quality);
        };

        img.onerror = () => {
          URL.revokeObjectURL(objectUrl);
          showLoader(false);
          showTgAlert("Failed to load image for canvas manipulation.");
        };

        img.src = objectUrl;
      } catch (err) {
        showLoader(false);
        showTgAlert(`Processing Error: ${err.message}`);
      }
    });
  }

  // ===================================================================
  // SECTION G: PDF CREATOR (100% CLIENT-SIDE WITH jsPDF)
  // ===================================================================
  const pdfUploadBox = document.getElementById("pdf-upload-box");
  const pdfFileInput = document.getElementById("pdf-file-input");
  const pdfPlaceholder = document.getElementById("pdf-placeholder");
  const pdfPreviewWrapper = document.getElementById("pdf-preview-wrapper");
  const pdfPreviewImg = document.getElementById("pdf-preview-img");
  const btnPdfRemove = document.getElementById("btn-pdf-remove");
  const btnCreatePdf = document.getElementById("btn-create-pdf");
  const pdfResultContainer = document.getElementById("pdf-result-container");
  const pdfBeforeSize = document.getElementById("pdf-before-size");
  const pdfOutputSize = document.getElementById("pdf-output-size");
  const pdfOutputName = document.getElementById("pdf-output-name");
  const btnDownloadPdf = document.getElementById("btn-download-pdf");

  // 2. jsPDF DYNAMIC DOWNLOADER
  if (btnDownloadPdf) {
    btnDownloadPdf.addEventListener("click", (e) => {
      e.preventDefault();
      if (appState.currentPdf && appState.currentPdfName) {
        const pdfBlob = appState.currentPdf.output("blob");
        const pdfBlobUrl = createManagedUrl("pdfDownload", pdfBlob);
        const pdfDataUrl = appState.currentPdf.output("datauristring");
        
        triggerDownload(pdfBlobUrl, pdfDataUrl, appState.currentPdfName);
      } else {
        showTgAlert("No PDF available to download.");
      }
    });
  }

  if (pdfUploadBox && pdfFileInput) {
    pdfUploadBox.addEventListener("click", () => {
      if (!appState.pdfFile) pdfFileInput.click();
    });

    pdfFileInput.addEventListener("change", (e) => {
      if (e.target.files && e.target.files.length) {
        appState.pdfFile = e.target.files[0];
        pdfPreviewImg.src = createManagedUrl("pdfPreview", appState.pdfFile);
        pdfPlaceholder.style.display = "none";
        pdfPreviewWrapper.style.display = "flex";
        pdfResultContainer.style.display = "none";
      }
    });
  }

  if (btnPdfRemove) {
    btnPdfRemove.addEventListener("click", (e) => {
      e.stopPropagation();
      appState.pdfFile = null;
      appState.currentPdf = null;
      appState.currentPdfName = null;
      revokeManagedUrl("pdfPreview");
      revokeManagedUrl("pdfDownload");
      pdfFileInput.value = "";
      pdfPlaceholder.style.display = "flex";
      pdfPreviewWrapper.style.display = "none";
      pdfResultContainer.style.display = "none";
    });
  }

  if (btnCreatePdf) {
    btnCreatePdf.addEventListener("click", async () => {
      if (!appState.pdfFile) {
        showTgAlert("Please select an image to convert to PDF!");
        return;
      }

      if (!checkCreditsAvailable()) return;

      showLoader(true, "Compiling PDF document locally...");

      try {
        const img = new Image();
        const objectUrl = URL.createObjectURL(appState.pdfFile);

        await new Promise((resolve, reject) => {
          img.onload = () => resolve();
          img.onerror = () => reject(new Error("Failed to load image for PDF compilation"));
          img.src = objectUrl;
        });

        const width = img.naturalWidth;
        const height = img.naturalHeight;
        const isLandscape = width > height;

        const canvas = document.createElement("canvas");
        canvas.width = width;
        canvas.height = height;
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#FFFFFF";
        ctx.fillRect(0, 0, width, height);
        ctx.drawImage(img, 0, 0, width, height);

        const imgData = canvas.toDataURL("image/jpeg", 0.95);

        const jsPDFClass = window.jspdf?.jsPDF;
        if (!jsPDFClass) {
          throw new Error("jsPDF library is not loaded. Please verify your connection.");
        }

        const pdf = new jsPDFClass({
          orientation: isLandscape ? "landscape" : "portrait",
          unit: "px",
          format: [width, height]
        });

        pdf.addImage(imgData, "JPEG", 0, 0, width, height);
        const pdfBlob = pdf.output("blob");
        URL.revokeObjectURL(objectUrl);

        const deducted = await triggerDeductCredit();
        if (!deducted) {
          showLoader(false);
          return;
        }

        appState.currentPdf = pdf;

        const cleanName = appState.pdfFile.name.substring(0, appState.pdfFile.name.lastIndexOf('.')) || "document";
        const docTitle = `${cleanName}.pdf`;
        appState.currentPdfName = docTitle;

        if (pdfBeforeSize) pdfBeforeSize.textContent = formatBytes(appState.pdfFile.size);
        if (pdfOutputSize) pdfOutputSize.textContent = formatBytes(pdfBlob.size);
        if (pdfOutputName) pdfOutputName.textContent = docTitle;

        pdfResultContainer.style.display = "flex";

        showLoader(false);
        if (tg?.HapticFeedback) tg.HapticFeedback.notificationOccurred("success");
      } catch (err) {
        showLoader(false);
        showTgAlert(`PDF Generation Error: ${err.message}`);
      }
    });
  }

  // ===================================================================
  // SECTION H: COMMON UTILITIES & ROBUST DOWNLOAD MANAGER
  // ===================================================================

  /**
   * Injects and displays a dynamic custom modal.
   */
  function showDownloadModal(title, message, btnText, btnAction) {
    const existing = document.getElementById("tg-download-modal");
    if (existing) existing.remove();

    const modalHtml = `
      <div id="tg-download-modal" style="position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.7); z-index: 9999; display: flex; justify-content: center; align-items: center; backdrop-filter: blur(4px); padding: 20px; box-sizing: border-box; opacity: 0; transition: opacity 0.3s ease;">
        <div style="background: #151821; border-radius: 16px; width: 100%; max-width: 320px; padding: 24px; text-align: center; box-shadow: 0 10px 25px rgba(0,0,0,0.5); position: relative; transform: translateY(20px); transition: transform 0.3s ease;">
          <button id="tg-dl-close" style="position: absolute; top: 12px; right: 12px; background: transparent; border: none; color: #888; font-size: 24px; cursor: pointer; padding: 4px; line-height: 1;">&times;</button>
          
          <div style="font-size: 40px; margin-bottom: 16px;">⚠️</div>
          <h3 style="margin: 0 0 12px 0; color: #fff; font-size: 18px; font-family: -apple-system, BlinkMacSystemFont, sans-serif;">${title}</h3>
          <p style="margin: 0 0 20px 0; color: #a1a1aa; font-size: 14px; line-height: 1.5; font-family: -apple-system, BlinkMacSystemFont, sans-serif;">${message}</p>
          
          <button id="tg-dl-action" style="width: 100%; background: linear-gradient(135deg, #3b82f6, #2563eb); color: #fff; border: none; border-radius: 8px; padding: 12px 16px; font-size: 15px; font-weight: 600; cursor: pointer; display: flex; align-items: center; justify-content: center; gap: 8px; font-family: -apple-system, BlinkMacSystemFont, sans-serif; box-shadow: 0 4px 12px rgba(37, 99, 235, 0.3);">
            ${btnText}
          </button>
        </div>
      </div>
    `;

    document.body.insertAdjacentHTML('beforeend', modalHtml);

    const modal = document.getElementById("tg-download-modal");
    const inner = modal.querySelector('div');
    
    // Animate in
    requestAnimationFrame(() => {
      modal.style.opacity = '1';
      inner.style.transform = 'translateY(0)';
    });

    function closeModal() {
      modal.style.opacity = '0';
      inner.style.transform = 'translateY(20px)';
      setTimeout(() => modal.remove(), 300);
    }

    document.getElementById("tg-dl-close").addEventListener("click", closeModal);
    document.getElementById("tg-dl-action").addEventListener("click", () => {
      if (btnAction) {
        btnAction(closeModal);
      } else {
        closeModal();
      }
    });
  }

  /**
   * Universal File Downloader
   * Protects against Telegram In-App Browser blocking blobs by auto-uploading images to Cloudinary fallback.
   */
  async function triggerDownload(blobUrl, dataUrl, filename) {
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    const isTelegramEnv =
      navigator.userAgent.toLowerCase().includes("telegram") ||
      typeof window.TelegramWebviewProxy !== "undefined" ||
      Boolean(tg && tg.initData);

    const activeUserId =
      (appState && appState.user && appState.user.id) ||
      (tg && tg.initDataUnsafe && tg.initDataUnsafe.user && tg.initDataUnsafe.user.id
        ? String(tg.initDataUnsafe.user.id)
        : null);

    // Inside Telegram Mini App: Use Animated Send-to-DM Roadmap for BOTH Images & PDFs
    if (isTelegramEnv && activeUserId && typeof window.startDmTransferRoadmap === "function") {
      window.startDmTransferRoadmap({
        blobUrl,
        dataUrl,
        filename: filename || "editmedia_output.png",
        userId: String(activeUserId)
      });
      return;
    }

    // Standard Native Web Browser Download
    try {
      const link = document.createElement("a");
      link.style.display = "none";
      link.href = blobUrl || dataUrl;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
    } catch (e) {
      console.error("Standard download failed:", e);
      showTgAlert("Unable to download the file directly. Try long-pressing the image to save it.");
    }
  }

  function showLoader(show, message = "Processing asset...") {
    const loader = document.getElementById("async-loader");
    const loaderMsg = document.getElementById("loader-status-msg");
    if (loaderMsg) loaderMsg.textContent = message;
    if (loader) loader.style.display = show ? "flex" : "none";
  }

  function showTgAlert(msg) {
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    if (tg && typeof tg.showAlert === "function") {
      try {
        tg.showAlert(String(msg));
        return;
      } catch (_) {}
    }
    alert(msg);
  }

  function formatBytes(bytes, decimals = 1) {
    if (!+bytes) return "0 Bytes";
    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ["Bytes", "KB", "MB", "GB"];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(dm))} ${sizes[i]}`;
  }

  function gcd(a, b) {
    return b === 0 ? a : gcd(b, a % b);
  }
});

// === PHASE 2.3: TELEGRAM MINI APP SDK & NEUMORPHISM THEME ENGINE ===
(function initEditMediaMiniApp() {
    const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
    const THEME_KEY = "editmedia_neu_theme";

    function applyTheme(theme) {
        const resolved = theme === "light" ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", resolved);
        try {
            localStorage.setItem(THEME_KEY, resolved);
        } catch (_) {}

        const btn = document.getElementById("theme-toggle-btn");
        if (btn) {
            btn.textContent = resolved === "dark" ? "☀" : "☾";
            btn.title = resolved === "dark" ? "Switch to Light Mode" : "Switch to Dark Mode";
        }

        if (tg) {
            try {
                const bg = resolved === "dark" ? "#161923" : "#e6ebf2";
                const hdr = resolved === "dark" ? "#1b1f2c" : "#ebf0f6";
                if (typeof tg.setBackgroundColor === "function") tg.setBackgroundColor(bg);
                if (typeof tg.setHeaderColor === "function") tg.setHeaderColor(hdr);
            } catch (_) {}
        }
    }

    function triggerHaptic(style) {
        if (tg && tg.HapticFeedback && typeof tg.HapticFeedback.impactOccurred === "function") {
            try {
                tg.HapticFeedback.impactOccurred(style || "light");
            } catch (_) {}
        }
    }

    function boot() {
        if (tg) {
            try {
                tg.ready();
                tg.expand();
            } catch (_) {}
        }

        let savedTheme = null;
        try {
            savedTheme = localStorage.getItem(THEME_KEY);
        } catch (_) {}
        const initialTheme = savedTheme || (tg && tg.colorScheme === "light" ? "light" : "dark");
        applyTheme(initialTheme);

        const toggleBtn = document.getElementById("theme-toggle-btn");
        if (toggleBtn && !toggleBtn.dataset.boundTheme) {
            toggleBtn.dataset.boundTheme = "1";
            toggleBtn.addEventListener("click", () => {
                const cur = document.documentElement.getAttribute("data-theme") || "dark";
                applyTheme(cur === "dark" ? "light" : "dark");
                triggerHaptic("medium");
            });
        }

        // Subtle tactile haptic feedback on buttons and bottom navigation
        document.addEventListener("click", (ev) => {
            const target = ev.target && ev.target.closest ? ev.target.closest("button, .nav-item, .tab-btn") : null;
            if (target && target.id !== "theme-toggle-btn") {
                triggerHaptic("light");
            }
        }, { passive: true });
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
})();
// === END PHASE 2.3 THEME ENGINE ===

// === PHASE 2.4: SEND-TO-DM ANIMATED ROADMAP CONTROLLER ===
(function initDmRoadmapEngine() {
    const state = {
        active: false,
        cancelled: false,
        minimized: false,
        status: "idle", // idle | running | done | cancelled | error
        xhr: null,
        prepTimer: null,
        relayTimer: null,
        lastPayload: null,
        progress: 0
    };

    function tgHaptic(type, val) {
        const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
        if (!tg || !tg.HapticFeedback) return;
        try {
            if (type === "notify" && typeof tg.HapticFeedback.notificationOccurred === "function") {
                tg.HapticFeedback.notificationOccurred(val || "success");
            } else if (typeof tg.HapticFeedback.impactOccurred === "function") {
                tg.HapticFeedback.impactOccurred(val || "light");
            }
        } catch (_) {}
    }

    function fmtSize(bytes) {
        if (!bytes || bytes <= 0) return "0 KB";
        if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(2) + " MB";
        return Math.max(1, Math.round(bytes / 1024)) + " KB";
    }

    function ensureElements() {
        let overlay = document.getElementById("dm-roadmap-overlay");
        if (!overlay) {
            overlay = document.createElement("div");
            overlay.id = "dm-roadmap-overlay";
            overlay.className = "dm-overlay";
            overlay.innerHTML = `
                <div class="dm-card" role="dialog" aria-modal="true" aria-label="Send to Telegram DM">
                    <div class="dm-header">
                        <div class="dm-title-group">
                            <span class="dm-title">◈ Send to Telegram DM</span>
                            <span id="dm-file-meta" class="dm-file-meta">Preparing file...</span>
                        </div>
                        <button id="dm-min-btn" class="dm-min-btn" type="button" title="Run in Background">—</button>
                    </div>

                    <div class="dm-roadmap">
                        <div class="dm-road-track">
                            <div id="dm-road-fill" class="dm-road-fill"></div>
                        </div>
                        <div class="dm-step" data-step="1">
                            <div class="dm-node">◈</div>
                            <div class="dm-step-label">Prepare</div>
                        </div>
                        <div class="dm-step" data-step="2">
                            <div class="dm-node">↗</div>
                            <div class="dm-step-label">Upload</div>
                        </div>
                        <div class="dm-step" data-step="3">
                            <div class="dm-node">◉</div>
                            <div class="dm-step-label">Relay</div>
                        </div>
                        <div class="dm-step" data-step="4">
                            <div class="dm-node">✓</div>
                            <div class="dm-step-label">In DM</div>
                        </div>
                    </div>

                    <div class="dm-progress-row">
                        <span id="dm-status-text" class="dm-status-text">Initializing transfer...</span>
                        <span id="dm-percent" class="dm-percent">0%</span>
                    </div>

                    <div class="dm-bar-shell">
                        <div id="dm-bar-fill" class="dm-bar-fill"></div>
                    </div>

                    <div id="dm-credit-note" class="dm-credit-note">
                        ◆ 0 credits charged for DM delivery · Safe to stop anytime
                    </div>

                    <div id="dm-actions" class="dm-actions"></div>
                </div>
            `;
            document.body.appendChild(overlay);

            // Tapping backdrop minimizes to background (never kills active upload)
            overlay.addEventListener("click", (ev) => {
                if (ev.target === overlay) {
                    if (state.status === "running") {
                        minimizePopup();
                    } else {
                        closeAll();
                    }
                }
            });

            overlay.querySelector("#dm-min-btn").addEventListener("click", () => {
                if (state.status === "running") {
                    minimizePopup();
                } else {
                    closeAll();
                }
            });
        }

        let pill = document.getElementById("dm-bg-pill");
        if (!pill) {
            pill = document.createElement("button");
            pill.id = "dm-bg-pill";
            pill.type = "button";
            pill.className = "dm-bg-pill";
            pill.innerHTML = `<span class="dm-pill-dot"></span><span id="dm-pill-text">Sending 0%</span>`;
            document.body.appendChild(pill);
            pill.addEventListener("click", () => {
                reopenPopup();
            });
        }

        return { overlay, pill };
    }

    function clearTimers() {
        if (state.prepTimer) {
            clearTimeout(state.prepTimer);
            state.prepTimer = null;
        }
        if (state.relayTimer) {
            clearInterval(state.relayTimer);
            state.relayTimer = null;
        }
    }

    function setVisualState(stepNum, pct, statusMsg, mode) {
        state.progress = Math.max(0, Math.min(100, Math.round(pct)));
        const { overlay, pill } = ensureElements();

        const roadFill = overlay.querySelector("#dm-road-fill");
        const barFill = overlay.querySelector("#dm-bar-fill");
        const pctEl = overlay.querySelector("#dm-percent");
        const statusEl = overlay.querySelector("#dm-status-text");
        const pillText = pill.querySelector("#dm-pill-text");

        const roadPct = mode === "done" ? 100 : Math.min(100, Math.max(0, ((stepNum - 1) / 3) * 100 + (state.progress * 0.12)));
        roadFill.style.width = (mode === "done" ? 100 : Math.min(100, state.progress)) + "%";
        barFill.style.width = state.progress + "%";
        pctEl.textContent = state.progress + "%";
        statusEl.textContent = statusMsg;

        roadFill.classList.remove("done", "cancelled");
        barFill.classList.remove("done", "cancelled");
        pill.classList.remove("done", "error");

        if (mode === "done") {
            roadFill.classList.add("done");
            barFill.classList.add("done");
            pill.classList.add("done");
            pillText.textContent = "✓ Sent to DM · Tap";
        } else if (mode === "cancelled" || mode === "error") {
            roadFill.classList.add("cancelled");
            barFill.classList.add("cancelled");
            pill.classList.add("error");
            pillText.textContent = mode === "cancelled" ? "✕ Cancelled" : "✕ Transfer Failed";
        } else {
            pillText.textContent = `↗ Sending ${state.progress}%`;
        }

        overlay.querySelectorAll(".dm-step").forEach((el) => {
            const idx = Number(el.getAttribute("data-step"));
            el.classList.remove("active", "done", "error");
            if (mode === "done") {
                el.classList.add("done");
            } else if (mode === "cancelled" || mode === "error") {
                if (idx < stepNum) el.classList.add("done");
                else if (idx === stepNum) el.classList.add("error");
            } else {
                if (idx < stepNum) el.classList.add("done");
                else if (idx === stepNum) el.classList.add("active");
            }
        });
    }

    function renderButtons(mode) {
        const { overlay } = ensureElements();
        const actions = overlay.querySelector("#dm-actions");
        const note = overlay.querySelector("#dm-credit-note");
        actions.innerHTML = "";

        if (mode === "running") {
            note.textContent = "◆ 0 credits charged for DM delivery · Safe to stop anytime";
            const bgBtn = document.createElement("button");
            bgBtn.type = "button";
            bgBtn.className = "dm-btn dm-btn-bg";
            bgBtn.textContent = "↓ Hide in Background";
            bgBtn.onclick = minimizePopup;

            const stopBtn = document.createElement("button");
            stopBtn.type = "button";
            stopBtn.className = "dm-btn dm-btn-stop";
            stopBtn.textContent = "✕ Stop & Cancel";
            stopBtn.onclick = abortTransfer;

            actions.appendChild(bgBtn);
            actions.appendChild(stopBtn);
        } else if (mode === "done") {
            note.textContent = "✓ File arrived in your bot chat in original quality!";
            const doneBtn = document.createElement("button");
            doneBtn.type = "button";
            doneBtn.className = "dm-btn dm-btn-success";
            doneBtn.textContent = "✓ Done";
            doneBtn.onclick = closeAll;
            actions.appendChild(doneBtn);
        } else if (mode === "cancelled") {
            note.textContent = "✓ Stopped cleanly · No file sent & 0 credits deducted";
            const retryBtn = document.createElement("button");
            retryBtn.type = "button";
            retryBtn.className = "dm-btn dm-btn-primary";
            retryBtn.textContent = "↺ Send Again";
            retryBtn.onclick = () => {
                if (state.lastPayload) window.startDmTransferRoadmap(state.lastPayload);
            };

            const closeBtn = document.createElement("button");
            closeBtn.type = "button";
            closeBtn.className = "dm-btn dm-btn-bg";
            closeBtn.textContent = "✕ Close";
            closeBtn.onclick = closeAll;

            actions.appendChild(retryBtn);
            actions.appendChild(closeBtn);
        } else if (mode === "error") {
            note.textContent = "◆ Transfer failed · 0 credits were charged";
            const retryBtn = document.createElement("button");
            retryBtn.type = "button";
            retryBtn.className = "dm-btn dm-btn-primary";
            retryBtn.textContent = "↺ Retry DM";
            retryBtn.onclick = () => {
                if (state.lastPayload) window.startDmTransferRoadmap(state.lastPayload);
            };

            const closeBtn = document.createElement("button");
            closeBtn.type = "button";
            closeBtn.className = "dm-btn dm-btn-bg";
            closeBtn.textContent = "✕ Close";
            closeBtn.onclick = closeAll;

            actions.appendChild(retryBtn);
            actions.appendChild(closeBtn);
        }
    }

    function minimizePopup() {
        const { overlay, pill } = ensureElements();
        state.minimized = true;
        overlay.classList.remove("visible");
        pill.classList.add("visible");
        tgHaptic("impact", "light");
    }

    function reopenPopup() {
        const { overlay, pill } = ensureElements();
        state.minimized = false;
        pill.classList.remove("visible");
        overlay.classList.add("visible");
        tgHaptic("impact", "light");
    }

    function closeAll() {
        const { overlay, pill } = ensureElements();
        state.minimized = false;
        overlay.classList.remove("visible");
        pill.classList.remove("visible");
        if (state.status !== "running") {
            state.active = false;
            state.status = "idle";
        }
    }

    function abortTransfer() {
        state.cancelled = true;
        state.active = false;
        state.status = "cancelled";
        clearTimers();
        if (state.xhr) {
            try {
                state.xhr.abort();
            } catch (_) {}
            state.xhr = null;
        }
        const { pill } = ensureElements();
        pill.classList.remove("visible");
        setVisualState(2, state.progress, "Transfer stopped by you", "cancelled");
        renderButtons("cancelled");
        tgHaptic("notify", "warning");
    }

    async function startTransfer(payload) {
        if (state.active && state.status === "running") {
            reopenPopup();
            return;
        }

        clearTimers();
        state.active = true;
        state.cancelled = false;
        state.minimized = false;
        state.status = "running";
        state.lastPayload = payload;
        state.progress = 8;

        const { overlay, pill } = ensureElements();
        const metaEl = overlay.querySelector("#dm-file-meta");
        metaEl.textContent = `${payload.filename} · Preparing...`;

        pill.classList.remove("visible");
        overlay.classList.add("visible");
        renderButtons("running");
        setVisualState(1, 10, "Step 1/4: Preparing original file...", "running");
        tgHaptic("impact", "medium");

        let blob;
        try {
            const resp = await fetch(payload.blobUrl || payload.dataUrl);
            blob = await resp.blob();
        } catch (err) {
            if (state.cancelled) return;
            state.active = false;
            state.status = "error";
            setVisualState(1, 10, "Could not read exported file.", "error");
            renderButtons("error");
            tgHaptic("notify", "error");
            return;
        }

        if (state.cancelled) return;

        metaEl.textContent = `${payload.filename} · ${fmtSize(blob.size)}`;
        setVisualState(1, 18, "Step 1/4: Ready to send (tap Stop to cancel)", "running");

        // Short 900ms safety window so accidental taps can be aborted BEFORE bytes upload
        state.prepTimer = setTimeout(() => {
            if (state.cancelled) return;

            const formData = new FormData();
            formData.append("file", blob, payload.filename);
            formData.append("filename", payload.filename);
            formData.append("user_id", payload.userId);

            const xhr = new XMLHttpRequest();
            state.xhr = xhr;

            setVisualState(2, 22, "Step 2/4: Uploading to Studio server...", "running");

            xhr.upload.onprogress = (ev) => {
                if (state.cancelled) return;
                if (ev.lengthComputable && ev.total > 0) {
                    const ratio = ev.loaded / ev.total;
                    const mappedPct = 22 + ratio * 52; // 22% -> 74%
                    setVisualState(
                        2,
                        mappedPct,
                        `Step 2/4: Uploading ${fmtSize(ev.loaded)} / ${fmtSize(ev.total)}`,
                        "running"
                    );
                }
            };

            xhr.upload.onload = () => {
                if (state.cancelled) return;
                let relayPct = 76;
                setVisualState(3, relayPct, "Step 3/4: Relaying to your Telegram DM...", "running");
                state.relayTimer = setInterval(() => {
                    if (state.cancelled || state.status !== "running") {
                        clearTimers();
                        return;
                    }
                    if (relayPct < 94) {
                        relayPct += 2;
                        setVisualState(3, relayPct, "Step 3/4: Delivering via Telegram Bot...", "running");
                    }
                }, 450);
            };

            xhr.onload = () => {
                clearTimers();
                state.xhr = null;
                if (state.cancelled) return;

                let data = {};
                try {
                    data = JSON.parse(xhr.responseText || "{}");
                } catch (_) {}

                if (xhr.status >= 200 && xhr.status < 300 && data.ok) {
                    state.active = false;
                    state.status = "done";
                    setVisualState(4, 100, "Step 4/4: Delivered to your Telegram DM!", "done");
                    renderButtons("done");
                    tgHaptic("notify", "success");
                } else {
                    state.active = false;
                    state.status = "error";
                    const errMsg = data.error || `Server error (${xhr.status})`;
                    setVisualState(3, state.progress, errMsg, "error");
                    renderButtons("error");
                    tgHaptic("notify", "error");
                }
            };

            xhr.onerror = () => {
                clearTimers();
                state.xhr = null;
                if (state.cancelled) return;
                state.active = false;
                state.status = "error";
                setVisualState(2, state.progress, "Network error during transfer.", "error");
                renderButtons("error");
                tgHaptic("notify", "error");
            };

            xhr.onabort = () => {
                clearTimers();
                state.xhr = null;
            };

            xhr.open("POST", "/api/send_to_dm", true);
            xhr.send(formData);
        }, 900);
    }

    window.startDmTransferRoadmap = startTransfer;
})();
// === END PHASE 2.4 ROADMAP CONTROLLER ===

