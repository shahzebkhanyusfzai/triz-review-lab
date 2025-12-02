let pollIntervalId = null;
let step2PollIntervalId = null;


// ------------ Step 1: Scrape form logic ------------

const scrapeForm = document.getElementById("scrape-form");

if (scrapeForm) {
  const scrapeBtn = document.getElementById("scrape-btn");
  const statusSection = document.getElementById("status-section");
  const statusLabel = document.getElementById("status-label");
  const statusPercent = document.getElementById("status-percent");
  const progressFill = document.getElementById("progress-fill");
  const statusMessage = document.getElementById("status-message");
  const statusOutput = document.getElementById("status-output");

  scrapeForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const subcategoryUrl = document.getElementById("subcategory-url").value;
    const maxReviews = document.getElementById("max-reviews").value;

    if (!subcategoryUrl || !maxReviews) return;

    // reset UI
    statusSection.classList.remove("hidden");
    statusLabel.textContent = "Status: Starting...";
    statusPercent.textContent = "0%";
    progressFill.style.width = "0%";
    statusMessage.textContent = "";
    statusOutput.textContent = "";

    scrapeBtn.disabled = true;
    scrapeBtn.textContent = "Scraping...";

    try {
      const res = await fetch("/api/start-scrape", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          subcategory_url: subcategoryUrl,
          max_reviews: parseInt(maxReviews, 10),
        }),
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to start scrape");
      }

      const jobId = data.job_id;
      statusLabel.textContent = "Status: Running...";

      // begin polling
      if (pollIntervalId) clearInterval(pollIntervalId);
      pollIntervalId = setInterval(() => pollProgress(jobId), 800);
    } catch (err) {
      console.error(err);
      statusLabel.textContent = "Status: Error";
      statusMessage.textContent = err.message || "Something went wrong.";
      scrapeBtn.disabled = false;
      scrapeBtn.textContent = "Scrape";
    }
  });

  async function pollProgress(jobId) {
    try {
      const res = await fetch(`/api/progress/${jobId}`);
      const data = await res.json();

      if (!res.ok) {
        throw new Error(data.error || "Failed to get progress");
      }

      const percent = data.percent || 0;
      statusPercent.textContent = `${percent}%`;
      progressFill.style.width = `${percent}%`;
      statusMessage.textContent = data.message || "";

      if (data.status === "completed") {
        // If backend knows which project was created, jump straight to Step 2
        if (data.project_id) {
          clearInterval(pollIntervalId);
          const redirectUrl =
            data.redirect_url || `/project/${data.project_id}`;
          window.location.href = redirectUrl;
          return;
        }

        statusLabel.textContent = "Status: Completed";
        if (data.output_path) {
          statusOutput.textContent = `Saved at: ${data.output_path}`;
        }
        clearInterval(pollIntervalId);
        scrapeBtn.disabled = false;
        scrapeBtn.textContent = "Scrape";
      } else if (data.status === "error") {
        statusLabel.textContent = "Status: Error";
        clearInterval(pollIntervalId);
        scrapeBtn.disabled = false;
        scrapeBtn.textContent = "Scrape";
      }
    } catch (err) {
      console.error(err);
      statusLabel.textContent = "Status: Error";
      statusMessage.textContent = err.message || "Error while polling.";
      clearInterval(pollIntervalId);
      scrapeBtn.disabled = false;
      scrapeBtn.textContent = "Scrape";
    }
  }
}

// ------------ Step 1: Upload CSV -> new project ------------

const uploadForm = document.getElementById("upload-form");

if (uploadForm) {
  const uploadBtn = document.getElementById("upload-btn");

  uploadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById("project-file");
    if (!fileInput || !fileInput.files || !fileInput.files.length) {
      alert("Please choose a CSV file first.");
      return;
    }

    const formData = new FormData();
    formData.append("file", fileInput.files[0]);

    const originalLabel = uploadBtn.textContent;
    uploadBtn.disabled = true;
    uploadBtn.textContent = "Uploading...";

    try {
      const res = await fetch("/api/upload-csv", {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to upload CSV");
      }

      // Automatically jump to Step 2 for this project
      if (data.redirect_url) {
        window.location.href = data.redirect_url;
      } else if (data.project_id) {
        window.location.href = `/project/${data.project_id}`;
      }
    } catch (err) {
      console.error(err);
      alert(err.message || "Error while uploading CSV");
      uploadBtn.disabled = false;
      uploadBtn.textContent = originalLabel;
    }
  });
}

// ------------ Home page: delete project ------------

const projectsList = document.querySelector(".projects-list");

if (projectsList) {
  projectsList.addEventListener("click", async (event) => {
    const btn = event.target.closest("[data-delete-project]");
    if (!btn) return;

    const projectId = btn.getAttribute("data-delete-project");
    if (!projectId) return;

    const confirmed = window.confirm(
      "Delete this project and its CSV file? This cannot be undone."
    );
    if (!confirmed) return;

    btn.disabled = true;

    try {
      const res = await fetch(`/api/projects/${projectId}`, {
        method: "DELETE",
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to delete project");
      }

      const row = btn.closest(".project-row");
      if (row) {
        row.remove();
      }

      const anyRowsLeft = projectsList.querySelector(".project-row");
      const emptyState = document.getElementById("empty-state");
      if (!anyRowsLeft && emptyState) {
        emptyState.classList.remove("hidden");
      }
    } catch (err) {
      console.error(err);
      alert(err.message || "Error while deleting project");
      btn.disabled = false;
    }
  });
}

// ------------ Step 2: Run / upload analysis ------------

// ------------ Step 2: Run / upload analysis ------------

// grab the elements first
const runStep2Btn = document.getElementById("run-step2-btn");
const step2Status = document.getElementById("step2-status");
const step2UploadForm = document.getElementById("step2-upload-form");

// ------------ Step 2 charts (Chart.js) ------------

let topicChart, problemChart, contradictionChart, themeChart;

async function loadStep2Charts(projectId) {
  const chartsContainer = document.getElementById("charts-container");
  const placeholder = document.getElementById("step2-placeholder");

  if (!projectId || !chartsContainer) return;

  try {
    const res = await fetch(`/api/projects/${projectId}/step2-data`);
    const data = await res.json();
    if (!res.ok) {
      console.error("step2-data HTTP error:", res.status, data.error);
      return;
    }

    const {
      topic_counts,
      problem_category_counts,
      contradiction_category_counts,
      openai_theme_counts,
    } = data;

    // If nothing exists yet, just keep the placeholder.
    if (
      !topic_counts &&
      !problem_category_counts &&
      !contradiction_category_counts &&
      !openai_theme_counts
    ) {
      return;
    }

    chartsContainer.classList.remove("hidden");
    if (placeholder) placeholder.classList.add("hidden");

    // Generic dark-mode friendly horizontal bar chart
    function makeBarChart(canvasId, chartRef, labels, counts, extra = {}) {
      const canvas = document.getElementById(canvasId);
      if (!canvas || !labels || !labels.length) return chartRef;

      const ctx = canvas.getContext("2d");
      if (chartRef) chartRef.destroy();

      // For theme chart we want full labels in tooltips
      const fullLabels = extra.fullLabels || labels;

      return new Chart(ctx, {
        type: "bar",
        data: {
          labels: labels,
          datasets: [
            {
              label: "Reviews",
              data: counts,
            },
          ],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          layout: {
            padding: { left: 4, right: 12, top: 8, bottom: 8 },
          },
          plugins: {
            legend: {
              display: false,
            },
            tooltip: {
              callbacks: {
                label: function (context) {
                  const idx = context.dataIndex;
                  const full = fullLabels[idx] || context.label;
                  return `${full}: ${context.parsed.x}`;
                },
              },
            },
          },
          scales: {
            x: {
              beginAtZero: true,
              ticks: {
                color: "#e5e7eb",
                font: { size: 10 },
              },
              grid: {
                color: "rgba(148, 163, 184, 0.25)",
              },
            },
            y: {
              ticks: {
                color: "#e5e7eb",
                font: { size: 11 },
              },
              grid: {
                display: false,
              },
            },
          },
        },
      });
    }

    // --- Topic chart ---
    if (topic_counts) {
      topicChart = makeBarChart(
        "topic-chart",
        topicChart,
        topic_counts.labels,
        topic_counts.counts
      );
    }

    // --- Problem categories ---
    if (problem_category_counts) {
      problemChart = makeBarChart(
        "problem-chart",
        problemChart,
        problem_category_counts.labels,
        problem_category_counts.counts
      );
    }

    // --- Contradiction categories ---
    if (contradiction_category_counts) {
      contradictionChart = makeBarChart(
        "contradiction-chart",
        contradictionChart,
        contradiction_category_counts.labels,
        contradiction_category_counts.counts
      );
    }

    // --- OpenAI themes: short axis labels (C1, C2, …), full text in tooltip ---
    if (openai_theme_counts) {
      const fullThemeLabels = openai_theme_counts.labels || [];

      const shortThemeLabels = fullThemeLabels.map((label) => {
        // Expect things like "C1 – Suction Stability vs Adjustability"
        const parts = label.split("–");
        if (parts.length > 1) {
          return parts[0].trim(); // "C1"
        }
        // Fallback: truncate long names
        return label.length > 18 ? label.slice(0, 18) + "…" : label;
      });

      themeChart = makeBarChart(
        "theme-chart",
        themeChart,
        shortThemeLabels,
        openai_theme_counts.counts,
        { fullLabels: fullThemeLabels }
      );
    }
  } catch (err) {
    console.error("Error loading Step 2 charts:", err);
  }
}


if (runStep2Btn && step2Status) {
  const projectId = runStep2Btn.getAttribute("data-project-id");

async function pollStep2Status() {
    if (!projectId) return;

    try {
        const res = await fetch(`/api/projects/${projectId}/step2-status`);

        if (!res.ok) {
        console.error("step2-status HTTP error:", res.status);
        step2Status.textContent =
            `Server returned ${res.status} for Step 2 status.`;
        clearInterval(step2PollIntervalId);
        step2PollIntervalId = null;
        runStep2Btn.disabled = false;
        runStep2Btn.textContent = "Run Step 2";
        return;
        }

        const data = await res.json();

        if (data.message) {
        step2Status.textContent = data.message;
        }

        if (data.status === "running") {
        runStep2Btn.disabled = true;
        runStep2Btn.textContent = "Running Step 2...";
        } else if (data.status === "completed") {
        clearInterval(step2PollIntervalId);
        step2PollIntervalId = null;
        runStep2Btn.disabled = false;
        runStep2Btn.textContent = "Re-run Step 2";

        // Load / refresh charts now that all CSVs & JSON exist
        loadStep2Charts(projectId);

        } else if (data.status === "error") {
        clearInterval(step2PollIntervalId);
        step2PollIntervalId = null;
        runStep2Btn.disabled = false;
        runStep2Btn.textContent = "Run Step 2";
        alert(data.message || "Error while running Step 2.");
        } else if (data.status === "idle") {
        // do nothing
        }
    } catch (err) {
        console.error(err);
        step2Status.textContent =
        "Error while polling Step 2 status. Check server logs.";
        clearInterval(step2PollIntervalId);
        step2PollIntervalId = null;
        runStep2Btn.disabled = false;
        runStep2Btn.textContent = "Run Step 2";
    }
    }

  runStep2Btn.addEventListener("click", async () => {
    if (!projectId) return;

    step2Status.textContent = "Starting Step 2 analysis...";
    runStep2Btn.disabled = true;
    runStep2Btn.textContent = "Running Step 2...";

    try {
      const res = await fetch(`/api/projects/${projectId}/run-step2`, {
        method: "POST",
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to start Step 2");
      }

      if (data.message) {
        step2Status.textContent = data.message;
      }

      if (step2PollIntervalId) clearInterval(step2PollIntervalId);
      step2PollIntervalId = setInterval(pollStep2Status, 1500);
    } catch (err) {
      console.error(err);
      step2Status.textContent =
        err.message || "Error while starting Step 2.";
      runStep2Btn.disabled = false;
      runStep2Btn.textContent = "Run Step 2";
    }
  });

  // On page load, check if something is already running/completed
  pollStep2Status();
  loadStep2Charts(projectId);

}

// upload form wiring
if (step2UploadForm) {
  const step2UploadBtn = document.getElementById("step2-upload-btn");

  step2UploadForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const projectId = step2UploadForm.getAttribute("data-project-id");
    const fileInput = document.getElementById("step2-file");

    if (!projectId) {
      alert("Missing project id.");
      return;
    }
    if (!fileInput || !fileInput.files || !fileInput.files.length) {
      alert("Please choose a Step 2 results file first.");
      return;
    }

    const formData = new FormData();
    formData.append("file", fileInput.files[0]);

    const originalLabel = step2UploadBtn.textContent;
    step2UploadBtn.disabled = true;
    step2UploadBtn.textContent = "Uploading...";
    if (step2Status) step2Status.textContent = "";

    try {
      const res = await fetch(`/api/projects/${projectId}/upload-step2`, {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to upload Step 2 results");
      }

      if (step2Status) {
        step2Status.textContent =
          data.message || "Step 2 results uploaded.";
      }
    } catch (err) {
      console.error(err);
      if (step2Status) {
        step2Status.textContent =
          err.message || "Error while uploading Step 2 file.";
      }
    } finally {
      step2UploadBtn.disabled = false;
      step2UploadBtn.textContent = originalLabel;
    }
  });
}



// ------------ Step 3: Ideas + image generation ------------

const step3ThemeGrid = document.querySelector(".theme-grid[data-project-id]");

if (step3ThemeGrid) {
  const projectId = step3ThemeGrid.getAttribute("data-project-id");

  step3ThemeGrid.addEventListener("click", async (event) => {
    const btn = event.target.closest("[data-generate-image]");
    if (!btn) return;

    const themeId = btn.getAttribute("data-theme-id");
    const ideaIndex = btn.getAttribute("data-idea-index");

    if (!projectId || !themeId || ideaIndex === null) return;

    const originalLabel = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Generating...";

    try {
      const res = await fetch(`/api/projects/${projectId}/generate-image`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          theme_id: themeId,
          idea_index: parseInt(ideaIndex, 10),
        }),
      });

      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.error || "Failed to generate image");
      }

      const ideaCard = btn.closest(".idea-card");
      if (ideaCard) {
        let imgContainer = ideaCard.querySelector(".idea-image-container");
        if (!imgContainer) {
          imgContainer = document.createElement("div");
          imgContainer.className = "idea-image-container";
          ideaCard.appendChild(imgContainer);
        }

        let img = imgContainer.querySelector("img");
        if (!img) {
          img = document.createElement("img");
          img.className = "idea-image";
          imgContainer.appendChild(img);
        }
        img.src = data.image_url;
      }
    } catch (err) {
      console.error(err);
      alert(err.message || "Error while generating image");
    } finally {
      btn.disabled = false;
      btn.textContent = originalLabel;
    }
  });
}
