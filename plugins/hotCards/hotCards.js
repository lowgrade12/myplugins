(function () {
  "use strict";

  const _hc = window._hotCards = window._hotCards || {};

  // Import shared references from other hotCards files
  // (guaranteed available since hotCards.yml loads these files in order:
  //  configurationHandler → helpers → fetchInterceptor → stashHandler → hotCards)
  const {
    CARD_KEYS, DEFAULTS, setConfiguration,
    getRandomInt, getFixedBackgroundOpacity, waitForClass, waitForImageLoad,
    createElementFromHTML, onPathChange, registerPathChangeListener,
  } = _hc;

  const CONFIG = {};
  const CARDS = {};
  const CRITERIA = { tag: "t", rating: "r", disabled: "d" };

  // Export shared state for other hotCards files
  _hc.CONFIG = CONFIG;
  _hc.CARDS = CARDS;
  _hc.CRITERIA = CRITERIA;
// Custom CSS style presets for hot cards.
const STYLES = {
  default: getDefaultStylePreset(),
  hot: getHotStylePreset(),
  bronze: getBronzeStylePreset(),
  silver: getSilverStylePreset(),
  gold: getGoldStylePreset(),
  holo: getHoloStylePreset(),
  feature: getFeatureStylePreset(),
  pee: getPeeStylePreset(),
  missing: getMissingStylePreset(),
  diaper: getDiaperStylePreset(),
  machine: getMachineStylePreset(),
};
/**
 * URL regex patterns for each card type.
 * Maps card type keys to the routes where that card type should be processed.
 */
const CARD_PATTERNS = {
  gallery: /^\/(galleries|(performers|studios|tags)\/\d+\/galleries)$/,
  image: /^\/(images|(performers|studios|tags)\/\d+\/images|galleries\/\d+)$/,
  group: /^\/(groups|(groups\/\d+\/subgroups)|(performers|studios|tags)\/\d+\/groups)$/,
  performer: /^\/(performers(?:\/\d+\/appearswith)?|(performers|studios|tags)\/\d+\/performers)$/,
  scene: /^\/(scenes|(performers|studios|tags|groups)\/\d+\/scenes|(groups|galleries)\/\d+)$/,
  studio: /^\/(studios|(studios\/\d+\/childstudios)|(tags\/\d+\/studios))$/,
};
// Element to inject custom CSS styles.
const STYLE_ELEMENT = document.createElement("style");
document.head.appendChild(STYLE_ELEMENT);

// Current hot card selectors (one per configured value segment)
let hotCardClasses = _hc.hotCardClasses = [];
// Home page observer for detecting late-loading recommendation rows
let homeObserver = null;
let homeDebounceTimer = null;
let homeDisconnectTimer = null;

async function hotCardsSetup() {
  await setConfiguration();

  // Handle home hot cards separately
  if (CONFIG.settings.home && CONFIG.is.tagOrRatingBased) handleHomeHotCards();

  for (const [key, card] of Object.entries(CARDS)) {
    if (card.enabled && CARD_PATTERNS[key] && CONFIG.is.tagOrRatingBased) {
      registerPathChangeListener(CARD_PATTERNS[key], () => {
        handleHotCards(card.type);
      });
    }
  }

  /**
   * Cards are React-owned DOM nodes, so hot cards never move or wrap them:
   * doing so makes React's own removeChild/insertBefore calls throw
   * ("The node to be removed is not a child of this node") and unmounts the
   * whole page. Instead cards are only tagged with data attributes (which
   * React leaves alone) and styled from CSS. On navigation those tags are
   * cleared so the next page's cards are evaluated fresh.
   */
  function restoreCards() {
    cleanupHomeObserver();
    document.querySelectorAll("[data-hot-card]").forEach((el) => {
      delete el.dataset.hotCard;
      delete el.dataset.hotDeceased;
    });
    document.querySelectorAll("[data-hot-holo]").forEach((el) => {
      delete el.dataset.hotHolo;
    });
    document.querySelectorAll(".hot-holo-shine").forEach((el) => el.remove());
  }

  onPathChange(restoreCards);
}

/**
 * Add hot cards to the home page.
 *
 * Uses a MutationObserver on the document body to detect recommendation rows
 * and cards as they load asynchronously. Processes each card type's unprocessed
 * cards with debouncing to handle rows that appear at different times.
 */
function handleHomeHotCards() {
  const pattern = /^\/$/;
  registerPathChangeListener(pattern, () => {
    setupHomePageObserver();
  });
}

function cleanupHomeObserver() {
  if (homeObserver) {
    homeObserver.disconnect();
    homeObserver = null;
  }
  clearTimeout(homeDebounceTimer);
  homeDebounceTimer = null;
  clearTimeout(homeDisconnectTimer);
  homeDisconnectTimer = null;
}

/**
 * Process all enabled card types on the home page.
 * Only triggers handleHotCards for types that have unprocessed cards
 * (cards not yet tagged with data-hot-card).
 */
function processHomeCards() {
  Object.values(CARD_KEYS).forEach((type) => {
    if (!CARDS[type].enabled) return;
    const cardClass = CARDS[type].class;
    const hasUnprocessedCards = document.querySelector(
      `.recommendation-row .${cardClass}:not([data-hot-card])`
    );
    if (hasUnprocessedCards) {
      handleHotCards(type, true);
    }
  });
}

function setupHomePageObserver() {
  cleanupHomeObserver();

  homeObserver = new MutationObserver(() => {
    clearTimeout(homeDebounceTimer);
    homeDebounceTimer = setTimeout(processHomeCards, 250);
  });

  homeObserver.observe(document.body, { childList: true, subtree: true });

  // Initial processing for cards already in the DOM
  processHomeCards();

  // Auto-disconnect after 30 seconds to avoid indefinite observation
  homeDisconnectTimer = setTimeout(() => cleanupHomeObserver(), 30000);
}

function handleHotCards(type, isHome = false) {
  const card = CARDS[type];
  waitForClass(card.class, () => {
    createAndInsertHotCards(card.data, card.class, card.config, isHome);
    setHotCardStyling(card);
  });
}

/**
 * Wraps cards in "hot" elements based on specific conditions (tag or rating).
 *
 * On the home page, multiple GraphQL requests are intercepted,
 * each corresponding to a premade filter / user saved filter.
 *
 * This function is called for each card type enabled to add hot elements.
 *
 * The first time it runs, the hotCards array is populated,
 * so we need an additional flag to differentiate that we are on the home page.
 *
 * @param {Object} stashData - Data fetched from the GraphQL interceptor. e.g. stash.performers.
 * @param {string} cardClass - CSS class used to identify cards in the DOM. e.g. 'performer-card'.
 * @param {Object} config - User settings for the current card type.
 * @param {boolean} isHome - Flag indicating if the current page is the homepage.
 */
function createAndInsertHotCards(stashData, cardClass, config, isHome) {
  // Defensive check: ensure config is a valid object with expected properties
  if (!config || typeof config !== 'object') {
    console.warn('hotCards: Invalid config provided to createAndInsertHotCards. Expected config to be a valid object with value array property.');
    return;
  }

  const { criterion, value, style, card_opts } = config;

  // FIX: Add defensive check for undefined value to prevent "Cannot read properties of undefined (reading 'length')"
  // The value property should be an array of tag IDs or rating thresholds from the plugin settings
  if (!value || !Array.isArray(value)) {
    console.warn('hotCards: config.value is undefined or not an array, skipping card processing. Expected an array like ["tagId1"] or ["4", "5"]. Check your plugin settings.');
    return;
  }

  const cards = document.querySelectorAll(`.${cardClass}`);
  const isCriterionTagOrEmpty =
    CONFIG.is.tagBased &&
    (criterion === CRITERIA.tag || !criterion);
  const isCriterionRatingOrEmpty =
    CONFIG.is.ratingBased &&
    (criterion === CRITERIA.rating || !criterion);

  const isPerformerCard = cardClass === "performer-card";
  // Performers whose death_date was not in the intercepted data — need a batch query
  const deceasedCheckQueue = [];

  cards.forEach((card) => {
    // Skip cards that are already tagged as hot cards
    if (card.dataset.hotCard) return;

    // FIX: Some card layouts may not have a thumbnail-section link element,
    // skip processing for cards without proper structure
    const link = card.querySelector(".thumbnail-section > a");
    if (!link) return;

    const id = new URL(link.href).pathname.split("/").pop();
    const data = stashData[id];

    if (!data) return;

    const segmentParams = findMatchingValueSegment(
      value,
      data.tags,
      data.rating100,
      isCriterionTagOrEmpty,
      isCriterionRatingOrEmpty,
      style,
      card_opts
    );

    if (segmentParams) {
      const classId = segmentParams.value.join("-").replace(/[.\s]/g, "-");
      const hotCardEl = markHotCard(card, cardClass, classId);
      checkHoloCardAndAttachToDOM(
        hotCardEl,
        cardClass,
        segmentParams.style,
        segmentParams.cardOptions
      );
    }

    // Deceased performers get the "angel" card, whether or not they matched
    // a tier: matched cards keep their tier color in the middle of the fill,
    // unmatched (e.g. unrated) ones get a plain white fill.
    if (isPerformerCard) {
      const deceased = isDeceased(id, data);
      if (deceased) {
        markDeceased(card, cardClass);
      } else if (deceased === undefined) {
        // death_date not in the intercepted data — queue for batch lookup
        deceasedCheckQueue.push({ id, element: card, cardClass });
      }
    }
  });

  // Batch-fetch death dates for performers whose data didn't include the field
  if (deceasedCheckQueue.length > 0) {
    fetchAndApplyDeceasedStyling(deceasedCheckQueue);
  }
}

// Performer id -> has a death date, filled from intercepted data and lookups
// so unmatched cards aren't queried again on every pass.
const deceasedCache = new Map();
const pendingDeceasedIds = new Set();

/**
 * true/false when known, undefined when the death date still has to be fetched.
 */
function isDeceased(id, data) {
  if (data.death_date !== undefined) {
    deceasedCache.set(id, Boolean(data.death_date));
  }
  return deceasedCache.get(id);
}

/**
 * Marks a performer card as deceased. A card that matched no tier is also
 * tagged as a hot card so it gets the base border/fill pseudo-elements.
 */
function markDeceased(card, cardClass) {
  if (!card.dataset.hotCard) markHotCard(card, cardClass, "angel");
  card.dataset.hotDeceased = "";
}

function findMatchingValueSegment(
  value,
  tags,
  rating,
  isCriterionTagOrEmpty,
  isCriterionRatingOrEmpty,
  style,
  cardOptions
) {
  // FIX: Additional defensive check for value array
  if (!value || !Array.isArray(value) || value.length === 0) {
    return null;
  }

  // Detect whether thresholds use the 10-point decimal scale (0-10)
  // or the 5-star scale (1-5) by checking all value segments at once.
  const useDecimalScale = isCriterionRatingOrEmpty && detectDecimalRatingScale(value);

  for (let i = 0; i < value.length; i++) {
    const segment = value[i];
    const valueNotSet = segment.length === 0;
    const segmentOrValue = Array.isArray(segment) ? segment : value;

    if (
      (isCriterionTagOrEmpty &&
        matchesTagCriterion(tags, segmentOrValue, valueNotSet)) ||
      (isCriterionRatingOrEmpty &&
        matchesRatingCriterion(rating, segmentOrValue, valueNotSet, useDecimalScale))
    ) {
      const v = segmentOrValue || [""];
      const s = style[i] || style[0];
      const co = cardOptions[i] || cardOptions[0];
      return { value: v, style: s, cardOptions: co };
    }

    if (segmentOrValue === value) break;
  }
  return null;
}

/**
 * Detects whether the rating thresholds use the 10-point decimal scale (0-10)
 * rather than the 5-star scale (1-5).
 * Returns true if any threshold value is > 5 or has a non-zero decimal part,
 * which indicates the decimal rating system.
 * @param {Array} values - The full array of value segments from the card config
 * @returns {boolean}
 */
function detectDecimalRatingScale(values) {
  // Check the global threshold
  const globalThreshold = CONFIG.ratingThreshold;
  if (globalThreshold > 5 || (globalThreshold !== 0 && globalThreshold % 1 !== 0)) {
    return true;
  }

  // Check all per-card value segments
  for (const segment of values) {
    const items = Array.isArray(segment) ? segment : [segment];
    for (const item of items) {
      const num = parseFloat(item);
      if (!isNaN(num) && (num > 5 || num % 1 !== 0)) return true;
    }
  }
  return false;
}

function matchesTagCriterion(tags, valueSegment, valueNotSet) {
  if (!tags) return false;

  const tagIds = valueNotSet ? [CONFIG.tagId] : valueSegment;
  return tagIds.every((tagId) =>
    tags.some((t) => t.id === tagId || t.name === tagId)
  );
}

function matchesRatingCriterion(rating, valueSegment, valueNotSet, useDecimalScale) {
  if (!rating) return false;

  // Convert rating100 to the user-facing scale:
  // - 10-point decimal system (0.1-10.0): rating100 / 10
  // - 5-star system (1-5): rating100 / 20
  const parsedRating = useDecimalScale ? rating / 10 : rating / 20;
  const ratingThresholds = valueNotSet
    ? [CONFIG.ratingThreshold]
    : valueSegment;
  return ratingThresholds.length > 1
    ? ratingThresholds.some((t) => parseFloat(t) === parsedRating)
    : parsedRating >= parseFloat(ratingThresholds[0]);
}

/**
 * Tags a card as hot. The card stays exactly where React put it; the border
 * and fill are drawn by ::before/::after pseudo-elements inside the card
 * (see getHotCardPseudoElementString), so .card's overflow:hidden is no
 * longer a problem and no wrapper element is needed.
 */
function markHotCard(cardElement, className, classId) {
  cardElement.style.removeProperty("box-shadow");
  cardElement.dataset.hotCard = `hot-${className}-${classId}`;
  return cardElement;
}

function hotCardSelector(hotCardName) {
  return `[data-hot-card="${hotCardName}"]`;
}

/**
 * Sets the style of the hot card based on the user's configuration.
 */
function setHotCardStyling(card) {
  const { value, style, gradient_opts, hover_opts, card_opts } = card.config;

  // FIX: Add defensive check for value array
  // The value property should be an array from the parsed plugin settings
  if (!value || !Array.isArray(value)) {
    console.warn('hotCards: card.config.value is undefined or not an array in setHotCardStyling. Check your plugin settings configuration.');
    return;
  }

  const pseudoElementStyles = value.map((segment, index) => {
    const segmentOrValue = Array.isArray(segment) ? segment : value;
    const classId = segmentOrValue.join("-").replace(/[.\s]/g, "-");
    const hotCardClass = hotCardSelector(`hot-${card.class}-${classId}`);

    // Skip if styles for this selector were already injected
    if (hotCardClasses.includes(hotCardClass)) return;

    hotCardClasses.push(hotCardClass);
    const currentStyle = Array.isArray(style[index]) ? style[index] : style;
    const gradientOptions = gradient_opts[index] || gradient_opts[0];
    const hoverOptions = hover_opts[index] || hover_opts[0];
    const cardOptions = card_opts[index] || card_opts[0];

    // Expose the tier's main color so other styles (the deceased "angel"
    // card) can reuse it without knowing which preset produced it.
    const tierColorStr = getTierColorString(
      hotCardClass,
      style[index] || style[0]
    );

    // If there is only a single style, get the single color style
    if (style.length === 1 || style[index].length === 1) {
      return tierColorStr + getSingleColorStyle(
        hotCardClass,
        style[index] || style[0],
        gradientOptions,
        hoverOptions,
        cardOptions
      );
    }

    return tierColorStr + getCustomGradientStyle(
      hotCardClass,
      currentStyle,
      gradientOptions,
      hoverOptions,
      cardOptions
    );
  });

  // Join pseudo styles to the style element
  STYLE_ELEMENT.innerHTML += pseudoElementStyles.join("");
}

/**
 * Sets --hot-tier-color on a hot card class: a preset's hover color, a fixed
 * color as is, or the first color of a custom gradient.
 */
function getTierColorString(hotCardClass, segmentStyle) {
  const first = Array.isArray(segmentStyle) ? segmentStyle[0] : segmentStyle;
  if (!first) return "";
  const color = STYLES[first] ? STYLES[first].hover.color : first;
  return `${hotCardClass} { --hot-tier-color: ${color}; }`;
}

/**
 * Apply a single color style, which can be a style preset or a fixed color.
 */
function getSingleColorStyle(
  hotCardClass,
  color,
  gradientOptions,
  hoverOptions,
  cardOptions
) {
  return STYLES[color]
    ? getPresetStyle(
        hotCardClass,
        STYLES[color],
        gradientOptions,
        hoverOptions,
        cardOptions
      )
    : /**
       * Get a fixed color style.
       */
      getHotCardPseudoElementString(
        hotCardClass,
        color,
        hoverOptions,
        cardOptions
      );
}

/**
 * Apply a style preset.
 */
function getPresetStyle(
  hotCardClass,
  preset,
  gradientOptions,
  hoverOptions,
  cardOptions
) {
  const { gradient, hover, card } = preset;
  const { angle, animation } = gradientOptions;
  const { color: hoverColor, animation: hoverAnimation } = hoverOptions;

  // Update gradient options with preset defaults if not provided
  const updatedGradientOpts = {
    type: gradient.type,
    angle: angle !== DEFAULTS.gradient_opts.angle ? angle : gradient.angle,
    animation: animation || gradient.animation,
  };

  // Update hover options with preset defaults if not provided
  const updatedHoverOpts = {
    color: hoverColor !== DEFAULTS.hover_opts.color ? hoverColor : hover.color,
    animation: hoverAnimation || hover.animation,
  };

  // Update card options with preset defaults if not provided
  const updatedCardOpts = {
    fill:
      cardOptions.fill !== DEFAULTS.card_opts.fill
        ? cardOptions.fill
        : card.fill,
    opacity:
      cardOptions.opacity !== DEFAULTS.card_opts.opacity
        ? cardOptions.opacity
        : card.opacity,
    additional: card.additional,
  };

  return getCustomGradientStyle(
    hotCardClass,
    gradient.colors,
    updatedGradientOpts,
    updatedHoverOpts,
    updatedCardOpts
  );
}

/**
 * If there are more than one color, it's a custom gradient.
 */
function getCustomGradientStyle(
  hotCardClass,
  colors,
  gradientOptions,
  hoverOptions,
  cardOptions
) {
  const { type, angle, animation } = gradientOptions;
  const gradient = getGradient(type, angle, colors);
  return getHotCardPseudoElementString(
    hotCardClass,
    gradient,
    hoverOptions,
    cardOptions,
    animation
  );
}

function getGradient(type, positionAngle = "", colors) {
  const positionAngleStr = positionAngle ? `${positionAngle},` : "";
  if (type === "stacked") return colors.join(", ");
  return `${type}-gradient(${positionAngleStr} ${colors.join(", ")})`;
}

function getHotCardPseudoElementString(
  hotCardClass,
  background,
  hoverOptions,
  cardOptions,
  gradientAnimation = "",
  filter = ""
) {
  const opacity = getFixedBackgroundOpacity(cardOptions.opacity);
  const fill = /true/i.test(cardOptions.fill);
  const gradientAnimationStr =
    gradientAnimation === "none"
      ? "animation: none;"
      : `animation: move ${gradientAnimation};`;
  const hoverAnimationStr =
    hoverOptions.animation === "none"
      ? `box-shadow: none; animation: none;`
      : `animation: pulse ${hoverOptions.animation};`;
  const additionalAttrStr = cardOptions.additional || "";
  // ::before is the gradient border ring, ::after the gradient fill behind the
  // card content. Fill matches the old look of a translucent black card over
  // the gradient: black card background + gradient at (1 - black alpha).
  const cardFillStr = fill ? "background-color: #000 !important;" : "";
  const afterFillStr = fill
    ? `opacity: ${(1 - opacity).toFixed(2)};`
    : "display: none;";
  const filterStr = filter ? `filter: ${filter};` : "";

  return `${hotCardClass} {
      --hover-color: ${hoverOptions.color};
      ${hoverAnimationStr}
      ${cardFillStr}
    }
    ${hotCardClass}::before,
    ${hotCardClass}::after {
      background: ${background};
      background-size: 300% 300%;
      background-position: 0 50%;
      ${gradientAnimationStr}
      ${additionalAttrStr}
    }
    ${hotCardClass}::after {
      ${afterFillStr}
      ${filterStr}
    }`;
}

/**
 * Holo effect: a "shine" overlay drawn over the card image. The overlay is
 * inserted next to the image (never wrapping it) and positioned over the
 * image's box, so React-owned nodes are never moved.
 */
function checkHoloCardAndAttachToDOM(hotCardEl, cardClass, style, cardOptions) {
  if (style !== "holo") return;

  const animateCard = /true/i.test(cardOptions.animate);
  const cardClasses = ["image-card", "scene-card", "studio-card"];
  const classInArray = cardClasses.includes(cardClass);
  const isStudioCard = cardClass === "studio-card";
  const isImageOrSceneCard = classInArray && !isStudioCard;
  const classSuffix = isImageOrSceneCard ? "preview-image" : "image";
  const imgClass = `.${cardClass}-${classSuffix}`;
  const targetEl = hotCardEl.querySelector(imgClass);
  const container = targetEl?.parentElement;

  if (!container || container.querySelector(":scope > .hot-holo-shine")) return;

  const shineEl = createElementFromHTML(
    `<div class="holo shine hot-holo-shine"></div>`
  );
  const seedX = getRandomInt(100);
  const seedY = getRandomInt(100);

  const calculateAspectRatio = (width, height) => width / height;
  const calculateDegrees = (aspectRatio, degreesOffset) =>
    degreesOffset + Math.atan(aspectRatio) * (180 / Math.PI);
  const positionOverImage = () => {
    shineEl.style.top = `${targetEl.offsetTop}px`;
    shineEl.style.left = `${targetEl.offsetLeft}px`;
    shineEl.style.width = `${targetEl.offsetWidth}px`;
    shineEl.style.height = `${targetEl.offsetHeight}px`;
  };

  shineEl.style.setProperty("--posx", `${seedX}%`);
  shineEl.style.setProperty("--posy", `${seedY}%`);
  container.dataset.hotHolo = "";
  targetEl.after(shineEl);
  positionOverImage();

  // Keep the overlay aligned when the grid reflows (window resize, zoom slider)
  if (typeof ResizeObserver === "function") {
    const resizeObserver = new ResizeObserver(() => {
      if (!shineEl.isConnected || !targetEl.isConnected) {
        resizeObserver.disconnect();
        return;
      }
      positionOverImage();
    });
    resizeObserver.observe(targetEl);
  }

  waitForImageLoad(targetEl, () => {
    const studioCardMarginSize = 5;
    const isSceneCard = cardClass === "scene-card";
    const degreesOffset = isStudioCard ? 98 : isSceneCard ? 83 : 97;

    // Delay to ensure the card has finished resizing
    setTimeout(() => {
      if (!shineEl.isConnected) return;
      positionOverImage();

      const aspectRatio = isStudioCard
        ? calculateAspectRatio(
            hotCardEl.offsetWidth - studioCardMarginSize,
            hotCardEl.offsetHeight - studioCardMarginSize
          )
        : calculateAspectRatio(hotCardEl.offsetWidth, targetEl.offsetHeight);
      const degrees = isStudioCard
        ? Math.floor(calculateDegrees(aspectRatio, degreesOffset))
        : Math.round(calculateDegrees(aspectRatio, degreesOffset));

      shineEl.style.setProperty("--angle", `${degrees}deg`);
    }, 100);
  });

  if (animateCard) animateHoloCards(shineEl, seedX, seedY);
}

function animateHoloCards(holoEl, seedX, seedY) {
  const increment = 0.05;
  let posX = seedX;
  let posY = seedY;
  let add = increment;

  function animate() {
    // Stop animation loop if the element has been removed from the DOM
    if (!document.contains(holoEl)) return;
    posX += add;
    posY += add;

    if (posX > 100) add = -increment;
    if (posY > 100) add = -increment;
    if (posX < 0) add = increment;
    if (posY < 0) add = increment;

    holoEl.style.setProperty("--posx", `${posX}%`);
    holoEl.style.setProperty("--posy", `${posY}%`);

    requestAnimationFrame(animate);
  }
  animate();
}

function createCardStyle(
  hoverColor,
  hoverAnimation,
  gradientType,
  gradientAngle,
  gradientColors,
  gradientAnimation,
  fill = DEFAULTS.card_opts.fill,
  opacity = DEFAULTS.card_opts.opacity,
  additional,
  filter
) {
  return {
    hover: {
      color: hoverColor,
      animation: hoverAnimation,
    },
    gradient: {
      type: gradientType,
      angle: gradientAngle,
      colors: gradientColors,
      animation: gradientAnimation,
    },
    card: {
      fill,
      opacity,
      additional,
    },
    filter,
  };
}

function getDefaultStylePreset() {
  return createCardStyle(
    "#ff2409",
    "3s ease-in-out infinite",
    "linear",
    "60deg",
    [
      "hsl(224, 85%, 66%)",
      "hsl(269, 85%, 66%)",
      "hsl(314, 85%, 66%)",
      "hsl(359, 85%, 66%)",
      "hsl(44, 85%, 66%)",
      "hsl(357.2, 87.7%, 52.4%)",
      "hsl(301, 70.2%, 50%)",
      "hsl(179, 85%, 66%)",
    ],
    "4s alternate infinite"
  );
}

function getHotStylePreset() {
  return createCardStyle(
    "#a41111",
    "4s ease-in-out infinite",
    "radial",
    "",
    [
      "hsl(351.7, 86.5%, 62.4%)",
      "hsl(351.7, 86.4%, 46.1%)",
      "hsl(357, 86.6%, 49.6%)",
      "hsl(343.3, 73.1%, 39.4%)",
      "hsl(0, 84.9%, 36.5%)",
      "hsl(354.4, 72.9%, 40.6%)",
      "hsl(348.8, 92.9%, 44.1%)",
      "hsl(345, 80%, 49%)",
      "hsl(354.5, 83.1%, 46.5%)",
      "hsl(357, 86.6%, 49.6%)",
      "hsl(328.2, 73.9%, 22.5%)",
      "hsl(345, 81%, 49.4%)",
      "hsl(0, 70%, 31.4%)",
    ],
    "20s linear infinite"
  );
}

function getBronzeStylePreset() {
    return createCardStyle(
        "#7f4f28",
        "6s ease-in-out infinite",
        "linear",
        "45deg",
        [
            "hsl(30, 20%, 40%)",
            "hsl(40, 25%, 30%)",
            "hsl(35, 20%, 25%)",
            "hsl(40, 35%, 40%)",
            "hsl(20, 35%, 20%)",
            "hsl(25, 20%, 35%)",
            "hsl(15, 30%, 45%)",
            "hsl(10, 35%, 25%)"
          ],
        "8s ease-in-out infinite"
    );
}

function getSilverStylePreset() {
    return createCardStyle(
      "#c0c0c0",
      "6s ease-in-out infinite",
      "linear",
      "45deg",
      [
        "hsl(200, 5%, 80%)",
        "hsl(200, 8%, 65%)",
        "hsl(200, 10%, 55%)",
        "hsl(200, 8%, 72%)",
        "hsl(200, 10%, 40%)",
        "hsl(200, 5%, 58%)",
        "hsl(200, 3%, 85%)",
        "hsl(200, 5%, 48%)"
      ],
      "8s ease-in-out infinite"
    );
}

function getGoldStylePreset() {
  return createCardStyle(
    "#d4af37",
    "6s ease-in-out infinite",
    "linear",
    "45deg",
    [
      "hsl(19.9, 62.7%, 52.7%)",
      "hsl(45, 90.4%, 40.8%)",
      "hsl(40.2, 56.5%, 37.8%)",
      "hsl(42.1, 96.5%, 55.1%)",
      "hsl(30.4, 100%, 27.1%)",
      "hsl(30.8, 49.4%, 45.7%)",
      "hsl(20, 85%, 60%)",
      "hsl(14.9, 75.8%, 32.4%)",
    ],
    "8s ease-in-out infinite"
  );
}

/**
 * "feature" preset: cyan gradient, bright at the top fading to a darker
 * teal at the bottom (where the scene info sits), using the same
 * movement (gradient + hover animation timing) as the default preset.
 */
function getFeatureStylePreset() {
  return createCardStyle(
    "#22d3ee",
    "3s ease-in-out infinite",
    "linear",
    "180deg",
    [
      "hsl(180, 90%, 75%)",
      "hsl(185, 85%, 60%)",
      "hsl(190, 80%, 45%)",
      "hsl(195, 75%, 35%)",
      "hsl(195, 70%, 25%)",
      "hsl(195, 65%, 18%)",
    ],
    "4s alternate infinite"
  );
}

/**
 * "pee" preset: bright, saturated yellow-green gradient at the top fading
 * to a darker chartreuse at the bottom, using the same movement (gradient
 * + hover animation timing) as the default preset. The hue is pushed
 * further toward green (60-72) and kept lighter/more saturated than the
 * "gold" preset (which sits in the amber/orange-brown range) so the two
 * presets remain visually distinct.
 */
function getPeeStylePreset() {
  return createCardStyle(
    "#e8ff2e",
    "3s ease-in-out infinite",
    "linear",
    "180deg",
    [
      "hsl(68, 100%, 82%)",
      "hsl(65, 100%, 68%)",
      "hsl(62, 95%, 54%)",
      "hsl(60, 90%, 40%)",
      "hsl(58, 80%, 28%)",
      "hsl(55, 70%, 18%)",
    ],
    "4s alternate infinite"
  );
}

/**
 * "missing" preset: near-black gradient with subtle silvery highlights,
 * using the same diagonal movement (gradient + hover animation timing) as
 * the "bronze"/"silver"/"gold" presets. The lightness stays low (5-30%) so
 * the card reads as black at rest, while the desaturated highlight stops
 * give it the same sense of motion/shine as the other metallic presets.
 */
function getMissingStylePreset() {
  return createCardStyle(
    "#333333",
    "6s ease-in-out infinite",
    "linear",
    "45deg",
    [
      "hsl(0, 0%, 5%)",
      "hsl(0, 0%, 18%)",
      "hsl(0, 0%, 8%)",
      "hsl(0, 0%, 25%)",
      "hsl(0, 0%, 3%)",
      "hsl(0, 0%, 15%)",
      "hsl(0, 0%, 30%)",
      "hsl(0, 0%, 10%)",
    ],
    "8s ease-in-out infinite"
  );
}

/**
 * "diaper" preset: pink gradient, bright at the top fading to a darker
 * magenta at the bottom (where the scene info sits). Mirrors the "feature"
 * (cyan) preset's structure/movement (gradient + hover animation timing),
 * just with the hue shifted from cyan (~180) to pink (~330).
 */
function getDiaperStylePreset() {
  return createCardStyle(
    "#ffb7d5",
    "3s ease-in-out infinite",
    "linear",
    "180deg",
    [
      "hsl(330, 90%, 85%)",
      "hsl(330, 85%, 75%)",
      "hsl(330, 80%, 60%)",
      "hsl(330, 75%, 45%)",
      "hsl(330, 70%, 30%)",
      "hsl(330, 65%, 20%)",
    ],
    "4s alternate infinite"
  );
}

/**
 * "machine" preset: cool steel-blue metallic gradient, using the same
 * diagonal movement (gradient + hover animation timing) as the
 * "bronze"/"silver"/"gold" metallic presets, but shifted to a chrome/steel
 * hue (~200-210) instead of gold's warm amber or silver's neutral gray, so
 * it reads as machined metal for a "machine" tag while staying visually
 * distinct from the other metallic presets.
 */
function getMachineStylePreset() {
  return createCardStyle(
    "#5a7a8c",
    "6s ease-in-out infinite",
    "linear",
    "45deg",
    [
      "hsl(205, 30%, 60%)",
      "hsl(205, 35%, 40%)",
      "hsl(205, 40%, 28%)",
      "hsl(205, 30%, 48%)",
      "hsl(205, 45%, 18%)",
      "hsl(205, 25%, 35%)",
      "hsl(205, 20%, 65%)",
      "hsl(205, 40%, 22%)",
    ],
    "8s ease-in-out infinite"
  );
}

function getHoloStylePreset() {
  return createCardStyle(
    "#fbe1f6",
    "8s ease-in-out infinite",
    "stacked",
    "133deg",
    [
      "linear-gradient(180deg, #FFB7B7 0%, #727272 100%)",
      "radial-gradient(60.91% 100% at 50% 0%, #FFD1D1 0%, #260000 100%)",
      "linear-gradient(238.72deg, #FDD 0%, #720066 100%)",
      "linear-gradient(127.43deg, #0FF 0%, #F44 100%)",
      "radial-gradient(100.22% 100% at 70.57% 0%, #69e4a5 0%, #00FFE0 100%)",
      "linear-gradient(127.43deg, #B7D500 0%, #30F 100%)",
    ],
    "14s ease-in-out infinite",
    true,
    70,
    "background-blend-mode: screen, overlay, hard-light, color-burn, color-dodge, normal;"
  );
}

/**
 * Performs a GraphQL query against the Stash API.
 * @param {string} query - GraphQL query string.
 * @param {Object} variables - Query variables.
 * @returns {Promise<Object>} - Parsed JSON response.
 */
async function graphqlQuery(query, variables = {}) {
  const response = await fetch("/graphql", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  if (!response.ok) {
    throw new Error(`[hotCards] GraphQL request failed: ${response.status} ${response.statusText}`);
  }
  return response.json();
}

/**
 * Fetches death dates for a batch of performers and marks the cards of those
 * who have a death date set (see markDeceased).
 * @param {Array<{id: string, element: HTMLElement, cardClass: string}>} queue
 */
async function fetchAndApplyDeceasedStyling(queue) {
  if (!queue.length) return;
  // Skip ids an earlier, still-running lookup already asked for
  const ids = [...new Set(queue.map((item) => item.id))].filter(
    (id) => !pendingDeceasedIds.has(id)
  );
  if (!ids.length) return;
  ids.forEach((id) => pendingDeceasedIds.add(id));
  try {
    const result = await graphqlQuery(
      // findPerformers' own ids argument: PerformerFilterType has no id
      // field, so filtering on one fails validation (HTTP 400).
      `query FindPerformersDeathDates($ids: [ID!]) {
        findPerformers(ids: $ids, filter: { per_page: -1 }) {
          performers { id death_date }
        }
      }`,
      { ids }
    );
    const performers = result?.data?.findPerformers?.performers ?? [];
    performers.forEach((p) => deceasedCache.set(p.id, Boolean(p.death_date)));
    queue.forEach(({ id, element, cardClass }) => {
      if (deceasedCache.get(id) && element.isConnected) {
        markDeceased(element, cardClass);
      }
    });
  } catch (e) {
    console.error("[hotCards] Failed to fetch performer death dates:", e);
  } finally {
    ids.forEach((id) => pendingDeceasedIds.delete(id));
  }
}

hotCardsSetup();
})();
