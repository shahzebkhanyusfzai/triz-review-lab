// static/js/step3.js

document.addEventListener("DOMContentLoaded", () => {
  const themeGrid = document.querySelector(".theme-grid[data-project-id]");
  if (!themeGrid) {
    // Not on Step 3 page with rich ideas
    return;
  }

  const projectId = themeGrid.dataset.projectId;

  // ----- Merge / regenerate ideas controls -----
  const mergeBtn = document.getElementById("merge-generate-btn");
  const mergeCountLabel = document.getElementById("merge-count");
  const mergeStatus = document.getElementById("merge-status");
  const mergedContainer = document.getElementById("merged-ideas-container");

  // key => { theme_id, idea_index }
  const selectedMap = new Map();

  // Track checkbox selection on each idea card
  themeGrid.addEventListener("change", (evt) => {
    const cb = evt.target.closest("[data-merge-checkbox]");
    if (!cb) return;

    const themeId = cb.dataset.themeId;
    const ideaIndex = cb.dataset.ideaIndex;
    if (!themeId || ideaIndex === undefined) return;

    const key = `${themeId}::${ideaIndex}`;
    if (cb.checked) {
      selectedMap.set(key, {
        theme_id: themeId,
        idea_index: Number(ideaIndex),
      });
    } else {
      selectedMap.delete(key);
    }

    const count = selectedMap.size;
    if (mergeCountLabel) {
      mergeCountLabel.textContent = String(count);
    }
    if (mergeBtn) {
      mergeBtn.disabled = count === 0;
    }
  });

  // Build DOM card for a merged idea (no TRIZ, just concept + editable prompt)
  function buildMergedIdeaCard(idea) {
    const card = document.createElement("div");
    card.className = "merged-idea-card";

    const title = document.createElement("h2");
    title.className = "theme-title";
    title.textContent = idea.title || "Merged idea";
    card.appendChild(title);

    if (idea.description) {
      const desc = document.createElement("p");
      desc.className = "idea-description";
      desc.textContent = idea.description;
      card.appendChild(desc);
    }

    if (idea.image_prompt) {
      const promptWrapper = document.createElement("div");
      promptWrapper.className = "idea-prompt";

      const label = document.createElement("div");
      label.className = "prompt-label";
      label.textContent = "Image prompt";
      promptWrapper.appendChild(label);

      const textarea = document.createElement("textarea");
      textarea.className = "prompt-input";
      textarea.rows = 5;
      textarea.value = idea.image_prompt;
      promptWrapper.appendChild(textarea);

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn-secondary idea-generate-btn";
      // This adds data-generate-image attribute so the global handler sees it
      btn.dataset.generateImage = "1";
      btn.textContent = "Generate image";
      promptWrapper.appendChild(btn);

      card.appendChild(promptWrapper);

      const imgContainer = document.createElement("div");
      imgContainer.className = "idea-image-container";
      card.appendChild(imgContainer);
    }

    return card;
  }

  // Call backend to merge selected ideas into one improved idea
  if (mergeBtn) {
    mergeBtn.addEventListener("click", async () => {
      const selections = Array.from(selectedMap.values());
      if (!selections.length || !projectId) return;

      if (mergeStatus) {
        mergeStatus.textContent = "Generating merged idea...";
      }
      mergeBtn.disabled = true;
      mergeBtn.classList.add("is-loading");

      try {
        const resp = await fetch(
          `/api/projects/${projectId}/merge-ideas`,
          {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
            },
            body: JSON.stringify({ selections }),
          }
        );

        const data = await resp.json();
        if (!resp.ok) {
          throw new Error(data.error || "Merge API failed");
        }

        if (!data.idea) {
          throw new Error("Merge API returned no idea");
        }

        if (mergedContainer) {
          const card = buildMergedIdeaCard(data.idea);
          // Put newest merged idea at the top
          mergedContainer.prepend(card);
        }

        if (mergeStatus) {
          mergeStatus.textContent = "Merged idea generated.";
        }
      } catch (err) {
        console.error(err);
        if (mergeStatus) {
          mergeStatus.textContent =
            "Error: " + (err.message || "Failed to generate merged idea.");
        }
        alert(err.message || "Failed to generate merged idea.");
      } finally {
        mergeBtn.classList.remove("is-loading");
        mergeBtn.disabled = selectedMap.size === 0;
      }
    });
  }

  // ----- Shared image generation handler (normal + merged ideas) -----

  document.body.addEventListener("click", async (evt) => {
    const btn = evt.target.closest("[data-generate-image]");
    if (!btn || !projectId) return;

    const themeId = btn.dataset.themeId || "";
    const ideaIndexRaw = btn.dataset.ideaIndex;
    const ideaIndex =
      ideaIndexRaw === undefined || ideaIndexRaw === null || ideaIndexRaw === ""
        ? null
        : Number(ideaIndexRaw);

    const ideaCard =
      btn.closest(".idea-card") || btn.closest(".merged-idea-card");
    const imageContainer =
      ideaCard?.querySelector(".idea-image-container") || null;
    const promptInput = ideaCard?.querySelector(".prompt-input") || null;
    const prompt = promptInput?.value?.trim() || "";

    if (!prompt) {
      alert("Image prompt is empty.");
      return;
    }

    btn.disabled = true;
    const originalLabel = btn.textContent;
    btn.textContent = "Generating...";

    try {
      const resp = await fetch(
        `/api/projects/${projectId}/generate-image`,
        {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            theme_id: themeId,
            idea_index: ideaIndex,
            prompt: prompt, // always send the (possibly edited) prompt
          }),
        }
      );

      const data = await resp.json();
      if (!resp.ok) {
        throw new Error(data.error || "Image generation failed");
      }
      if (!data.image_url) {
        throw new Error("No image_url returned from API");
      }

      if (imageContainer) {
        const img = document.createElement("img");
        img.src = data.image_url;
        img.alt = themeId
          ? `${themeId} – idea ${ideaIndex !== null ? ideaIndex + 1 : ""}`
          : "Merged idea image";
        img.className = "idea-image";
        imageContainer.innerHTML = "";
        imageContainer.appendChild(img);
      }
    } catch (err) {
      console.error(err);
      alert("Image generation failed: " + (err.message || "Unknown error"));
    } finally {
      btn.disabled = false;
      btn.textContent = originalLabel;
    }
  });
});
