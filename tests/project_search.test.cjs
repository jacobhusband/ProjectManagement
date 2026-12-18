const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../script.js'), 'utf8');

function extract(name) {
  const match = source.match(
    new RegExp(String.raw`^(?:async )?function ${name}\([\s\S]*?^}\r?$`, 'm')
  );
  assert.ok(match, `${name} exists in script.js`);
  return match[0];
}

function createFakeDocument() {
  const createNode = (type, tagName = '') => ({
    nodeType: type,
    tagName,
    className: '',
    children: [],
    _text: '',
    get textContent() {
      if (this.children.length) {
        return this.children.map((child) => child.textContent).join('');
      }
      return this._text;
    },
    set textContent(value) {
      this._text = String(value ?? '');
      this.children = [];
    },
    appendChild(child) {
      if (child.nodeType === 11) {
        this.children.push(...child.children);
      } else {
        this.children.push(child);
      }
      return child;
    },
  });

  return {
    createDocumentFragment: () => createNode(11),
    createElement: (tag) => createNode(1, tag.toUpperCase()),
    createTextNode: (text) => {
      const node = createNode(3);
      node._text = String(text ?? '');
      return node;
    },
  };
}

function loadSearchHelpers(overrides = {}) {
  const document = createFakeDocument();
  const context = vm.createContext({
    document,
    el: (tag, props = {}) => {
      const node = document.createElement(tag);
      Object.assign(node, props);
      return node;
    },
    getProjectDeliverables: (project) =>
      Array.isArray(project?.deliverables) ? project.deliverables : [],
    syncDeliverableWorkItemFields: () => {},
    getEffectiveDueStr: (deliverable) =>
      deliverable?.due || deliverable?.hardDue || deliverable?.softDue || '',
    ...overrides,
  });

  for (const name of [
    'foldProjectSearchText',
    'normalizeProjectSearchText',
    'collapseProjectSearchPunctuation',
    'projectSearchEditDistance',
    'getProjectSearchAliasMaps',
    'buildFoldedTextMap',
    'buildElidedTextMap',
    'getHighlightNeedles',
    'findHighlightTextRanges',
    'highlightText',
    'extractAccountFromPath',
    'createContextSnippet',
    'parseProjectSearchQuery',
    'scoreProjectSearchTermMatchField',
    'doesProjectSearchTermMatchField',
    'scoreProjectForPicker',
    'filterProjectDeliverableRowsForSearch',
    'getMatchContext',
    'matches',
  ]) {
    vm.runInContext(extract(name), context);
  }
  return context;
}

const sampleProjects = [
  {
    id: '251476',
    name: 'AAA, 7935 Blue Diamond Rd., Las Vegas, NV',
    nick: 'Blue Diamond',
    path: 'M:\\MBH\\AAA\\2025\\251476 AAA, 7935 Blue Diamond Rd., Las Vegas, NV',
    notes: 'Coordinate service upgrade with NV Energy in Las Vegas.',
    deliverables: [
      { id: 'd_aaa_lv_permit', name: 'Permit Submittal', due: '11/25/2026', statuses: ['Waiting'] },
      { id: 'd_aaa_lv_rfi', name: 'RFI #1', due: '11/19/2026', statuses: ['In progress'] },
    ],
  },
  {
    id: '251208',
    name: 'AAA, 8225 Laguna Blvd. Ste 120, Elk Grove, CA',
    nick: '',
    path: 'M:\\MBH\\AAA\\251208 AAA, 8225 Laguna Blvd. Ste 120, Elk Grove, CA',
    notes: '',
    deliverables: [
      { id: 'd_aaa_eg_cd', name: 'CD Set', due: '12/01/2026', statuses: ['In progress'] },
    ],
  },
  {
    id: '260235',
    name: 'AAA, 2095 Diamond Blvd Suite B-135, Concord, CA',
    nick: 'Blue Diamond',
    path: 'M:\\MBH\\AAA\\2026\\260235 AAA, 2095 Diamond Blvd Suite B-135, Concord, CA',
    notes: '',
    deliverables: [
      { id: 'd_aaa_con_permit', name: 'Permit Submittal', due: '11/20/2026', statuses: ['Delivered'] },
      { id: 'd_aaa_con_rfi', name: 'RFI #2', due: '11/28/2026', statuses: ['Waiting'] },
    ],
  },
  {
    id: '260767',
    name: 'Taco Bell Cantina Expansion, 3717 S. Las Vegas Blvd. Suite #1C, Las Vegas, NV',
    nick: '',
    path: 'P:\\Valerio\\Taco Bell\\2026\\260767 Taco Bell Cantina Expansion, Las Vegas, NV',
    notes: '',
    deliverables: [
      { id: 'd_tb_lv', name: 'Permit Submittal', due: '11/22/2026', statuses: ['In progress'] },
    ],
  },
  {
    id: '250421',
    name: 'BofA, 3400 W. Magnolia Blvd., Burbank, CA',
    nick: '',
    path: '\\\\acies.lan\\cachedrive\\projects2\\Gensler\\BAC\\2025\\250421 BofA, 3400 W. Magnolia Blvd., Burbank, CA',
    notes: '',
    deliverables: [
      { id: 'd_bofa_burb', name: 'Plan Check Response', due: '11/19/2026', statuses: ['Pending Review'] },
    ],
  },
  {
    id: '251119',
    name: 'Montréal Clinic - Las Palmas, Vegas Rd',
    nick: '17th & Tustin',
    path: 'M:\\Ware Malcomb\\2025\\251119 Montreal Clinic',
    notes: '',
    deliverables: [
      { id: 'd_mtl_dd', name: 'DD90', due: '12/10/2026', statuses: ['In progress'] },
    ],
  },
];

test('multi-term project search finds AAA in Las Vegas regardless of order, quotes, commas, or connectors', () => {
  const { matches } = loadSearchHelpers();
  const findIds = (query) =>
    sampleProjects.filter((project) => matches(query, project)).map((project) => project.id);

  assert.deepEqual(findIds('AAA vegas'), ['251476']);
  assert.deepEqual(findIds('vegas AAA'), ['251476']);
  assert.deepEqual(findIds('"AAA" "vegas"'), ['251476']);
  assert.deepEqual(findIds('"AAA" and "vegas"'), ['251476']);
  assert.deepEqual(findIds('AAA and vegas'), ['251476']);
  assert.deepEqual(findIds('AAA, vegas'), ['251476']);
  assert.deepEqual(findIds('AAA + vegas'), ['251476']);
  assert.deepEqual(findIds('AAA'), ['251476', '251208', '260235']);
  assert.deepEqual(findIds('vegas'), ['251476', '260767', '251119']);
});

test('quoted phrases stay contiguous while unquoted terms match anywhere across fields', () => {
  const { matches } = loadSearchHelpers();
  const findIds = (query) =>
    sampleProjects.filter((project) => matches(query, project)).map((project) => project.id);

  // "las vegas" excludes "Las Palmas, Vegas Rd" (251119)
  assert.deepEqual(findIds('"las vegas"'), ['251476', '260767']);
  assert.deepEqual(findIds('"las vegas" aaa'), ['251476']);
  // Cross-field: name + nick
  assert.deepEqual(findIds('aaa blue diamond'), ['251476', '260235']);
  // Account extracted from path + name
  assert.deepEqual(findIds('gensler burbank'), ['250421']);
  assert.deepEqual(findIds('mbh concord'), ['260235']);
  // Path server/root noise does not falsely match projects
  assert.deepEqual(findIds('cachedrive'), []);
  assert.deepEqual(findIds('acies'), []);
  assert.deepEqual(findIds('projects2'), []);
  // Diacritics & connectors
  assert.deepEqual(findIds('montreal'), ['251119']);
  assert.deepEqual(findIds('17th and tustin'), ['251119']);
  assert.deepEqual(findIds('17th & tustin'), ['251119']);
});

test('project IDs support hyphen/hash formatting without confusing date searches', () => {
  const { matches } = loadSearchHelpers();
  const findIds = (query) =>
    sampleProjects.filter((project) => matches(query, project)).map((project) => project.id);

  assert.deepEqual(findIds('251476'), ['251476']);
  assert.deepEqual(findIds('#251476'), ['251476']);
  assert.deepEqual(findIds('25-1476'), ['251476']);
  // 11/19 matches deliverables due 11/19/2026, NOT project ID 251119
  assert.deepEqual(findIds('11/19'), ['251476', '250421']);
  assert.deepEqual(findIds('AAA 11/19'), ['251476']);
});

test('combining project and deliverable terms requires a single deliverable to cover remaining terms', () => {
  const { getMatchContext, filterProjectDeliverableRowsForSearch } = loadSearchHelpers();

  // "AAA permit waiting":
  // 251476 has Permit Submittal (Waiting) -> matches!
  // 260235 has Permit Submittal (Delivered) and RFI #2 (Waiting) -> must NOT match!
  const lvCtx = getMatchContext('AAA permit waiting', sampleProjects[0]);
  const concordCtx = getMatchContext('AAA permit waiting', sampleProjects[2]);
  assert.ok(lvCtx);
  assert.equal(lvCtx.allTermsMatchedProject, false);
  assert.deepEqual(
    Array.from(lvCtx.deliverables, (entry) => entry.deliverable.id),
    ['d_aaa_lv_permit']
  );
  assert.equal(concordCtx, null);

  // Filtering deliverable rows narrows to matching deliverables only when search needed them
  const lvRows = sampleProjects[0].deliverables.map((deliverable) => ({
    project: sampleProjects[0],
    deliverable,
  }));
  const mapDeliverableSearch = new Map([[sampleProjects[0], lvCtx]]);
  assert.deepEqual(
    Array.from(
      filterProjectDeliverableRowsForSearch(lvRows, mapDeliverableSearch),
      (row) => row.deliverable.id
    ),
    ['d_aaa_lv_permit']
  );

  // When all terms match on the project itself ("AAA vegas"), all deliverables stay visible
  const lvProjectCtx = getMatchContext('AAA vegas', sampleProjects[0]);
  assert.equal(lvProjectCtx.allTermsMatchedProject, true);
  const mapProjectSearch = new Map([[sampleProjects[0], lvProjectCtx]]);
  assert.deepEqual(
    Array.from(
      filterProjectDeliverableRowsForSearch(lvRows, mapProjectSearch),
      (row) => row.deliverable.id
    ),
    ['d_aaa_lv_permit', 'd_aaa_lv_rfi']
  );
});

test('highlightText and createContextSnippet highlight all matched multi-term tokens including accents', () => {
  const { parseProjectSearchQuery, highlightText, createContextSnippet } = loadSearchHelpers();

  const terms = parseProjectSearchQuery('AAA vegas');
  const frag = highlightText('AAA, 7935 Blue Diamond Rd., Las Vegas, NV', terms);
  assert.equal(frag.textContent, 'AAA, 7935 Blue Diamond Rd., Las Vegas, NV');
  const marks = frag.children
    .filter((child) => child.tagName === 'MARK')
    .map((child) => child.textContent);
  assert.deepEqual(marks, ['AAA', 'Vegas']);

  const accentFrag = highlightText('Montréal Clinic', parseProjectSearchQuery('montreal'));
  assert.equal(accentFrag.textContent, 'Montréal Clinic');
  assert.deepEqual(
    accentFrag.children
      .filter((child) => child.tagName === 'MARK')
      .map((child) => child.textContent),
    ['Montréal']
  );

  const longNote =
    'A'.repeat(80) + ' Coordinate AAA service upgrade in Las Vegas tomorrow.';
  const snippet = createContextSnippet(longNote, terms, 20);
  const snippetMarks = snippet.children
    .filter((child) => child.tagName === 'MARK')
    .map((child) => child.textContent);
  assert.ok(snippetMarks.includes('AAA'));
});

test('empty, whitespace, and lone-quote inputs are handled safely', () => {
  const { parseProjectSearchQuery, matches } = loadSearchHelpers();

  assert.deepEqual(Array.from(parseProjectSearchQuery('')), []);
  assert.deepEqual(Array.from(parseProjectSearchQuery('   ')), []);
  assert.deepEqual(Array.from(parseProjectSearchQuery('"')), []);
  assert.equal(matches('', sampleProjects[0]), true);
  assert.equal(matches('   ', sampleProjects[0]), true);
  assert.equal(matches('"', sampleProjects[0]), true);
  // Standalone connector stays searchable when it is the only token
  assert.equal(parseProjectSearchQuery('and').length, 1);
  assert.equal(parseProjectSearchQuery('&').length, 1);
  assert.equal(matches('&', sampleProjects[5]), true);
});

test('apostrophes, possessives, curly quotes, and intra-word punctuation match intuitively', () => {
  const { matches, highlightText, parseProjectSearchQuery } = loadSearchHelpers();
  const extraProjects = [
    { id: '260101', name: "Maggie's", nick: '', path: '', notes: '', deliverables: [] },
    { id: '260102', name: 'Maggie’s Café', nick: '', path: '', notes: '', deliverables: [] },
    { id: '260103', name: "O'Reilly Auto Parts", nick: '', path: '', notes: '', deliverables: [] },
    { id: '260104', name: 'Chick-fil-A, Orange, CA', nick: '', path: '', notes: '', deliverables: [] },
    { id: '260105', name: 'U.S. Bank - AT&T Plaza', nick: '', path: '', notes: '', deliverables: [] },
    { id: '260106', name: 'Maggie Bistro', nick: '', path: '', notes: '', deliverables: [] },
  ];
  const findIds = (query) =>
    extraProjects.filter((project) => matches(query, project)).map((project) => project.id);

  // Core user scenario: "Maggies" finds "Maggie's" and "Maggie’s Café" (and stem-matches "Maggie Bistro")
  assert.deepEqual(findIds('Maggies'), ['260101', '260102', '260106']);
  assert.deepEqual(findIds("Maggie's"), ['260101', '260102', '260106']);
  assert.deepEqual(findIds('Maggie’s'), ['260101', '260102', '260106']);
  assert.deepEqual(findIds('Maggie'), ['260101', '260102', '260106']);
  assert.deepEqual(findIds('"Maggie s"'), ['260101', '260102']);
  assert.deepEqual(findIds('OReilly'), ['260103']);
  assert.deepEqual(findIds("O'Reilly"), ['260103']);
  assert.deepEqual(findIds('O Reilly'), ['260103']);
  assert.deepEqual(findIds('Chickfila'), ['260104']);
  assert.deepEqual(findIds('Chick-fil-A'), ['260104']);
  assert.deepEqual(findIds('Chick fil A'), ['260104']);
  assert.deepEqual(findIds('US Bank'), ['260105']);
  assert.deepEqual(findIds('usbank'), ['260105']);
  assert.deepEqual(findIds('ATT'), ['260105']);

  // Highlighting maps through apostrophes and intra-word hyphens
  const maggieFrag = highlightText("Maggie's Café", parseProjectSearchQuery('Maggies'));
  assert.equal(maggieFrag.textContent, "Maggie's Café");
  assert.deepEqual(
    maggieFrag.children.filter((c) => c.tagName === 'MARK').map((c) => c.textContent),
    ["Maggie's"]
  );

  const cfaFrag = highlightText('Chick-fil-A, Orange, CA', parseProjectSearchQuery('chickfila'));
  assert.deepEqual(
    cfaFrag.children.filter((c) => c.tagName === 'MARK').map((c) => c.textContent),
    ['Chick-fil-A']
  );
});

test('abbreviations, engineering synonyms, US states, and compound words improve recall without noise', () => {
  const { matches, highlightText, parseProjectSearchQuery } = loadSearchHelpers();
  const findSampleIds = (query) =>
    sampleProjects.filter((project) => matches(query, project)).map((project) => project.id);

  // Client & street & state synonyms
  assert.deepEqual(findSampleIds('Bank of America Burbank'), ['250421']);
  assert.deepEqual(findSampleIds('BofA Magnolia Boulevard'), ['250421']);
  assert.deepEqual(findSampleIds('BofA California'), ['250421']);
  assert.deepEqual(findSampleIds('AAA Nevada'), ['251476']);
  assert.deepEqual(findSampleIds('AAA Blue Diamond Road'), ['251476']);
  // Plurals on deliverables
  assert.deepEqual(findSampleIds('AAA submittals waiting'), ['251476']);
  // Cross-space compound words respect word boundaries
  assert.deepEqual(findSampleIds('tacobell'), ['260767']);
  assert.deepEqual(findSampleIds('bluediamond'), ['251476', '260235']);
  assert.deepEqual(findSampleIds('lasvegas'), ['251476', '260767']);

  // State codes never falsely match ordinary English words like "or" in notes
  const stateProjects = [
    { id: '260201', name: 'Clinic, Portland, OR', nick: '', path: '', notes: '', deliverables: [] },
    { id: '260202', name: 'Power or Lighting Study', nick: '', path: '', notes: 'Check power or lighting in suite', deliverables: [] },
    { id: '260203', name: "St. Mary's Medical Center", nick: '', path: '', notes: '', deliverables: [{ id: 'd1', name: 'T24 Compliance', due: '', statuses: [] }] },
  ];
  assert.deepEqual(
    stateProjects.filter((p) => matches('Oregon', p)).map((p) => p.id),
    ['260201']
  );
  assert.deepEqual(
    stateProjects.filter((p) => matches('Saint Marys Ctr', p)).map((p) => p.id),
    ['260203']
  );
  assert.deepEqual(
    stateProjects.filter((p) => matches('Title 24', p)).map((p) => p.id),
    ['260203']
  );

  // Synonym highlighting
  const bofaFrag = highlightText(
    'BofA, 3400 W. Magnolia Blvd., Burbank, CA',
    parseProjectSearchQuery('Bank of America Boulevard California')
  );
  assert.deepEqual(
    bofaFrag.children.filter((c) => c.tagName === 'MARK').map((c) => c.textContent),
    ['BofA', 'Blvd', 'CA']
  );
});

test('typo tolerance catches misspellings and transpositions while keeping IDs strict and ranking exact matches first', () => {
  const { matches, highlightText, parseProjectSearchQuery, scoreProjectForPicker } = loadSearchHelpers();
  const projects = [
    { id: '260301', name: "Maggie's Restaurant", nick: '', path: '', notes: '', deliverables: [] },
    { id: '260302', name: 'Magpies Coffee', nick: '', path: '', notes: '', deliverables: [] },
    ...sampleProjects,
  ];
  const findIds = (query) =>
    projects.filter((project) => matches(query, project)).map((project) => project.id);

  // 1-edit deletion / transposition / substitution ("Magies" is 1 edit from both "Maggie's" and "Magpies")
  assert.deepEqual(findIds('Magies'), ['260301', '260302']);
  assert.deepEqual(findIds('Maggeis'), ['260301']);
  assert.deepEqual(findIds('Burbnak'), ['250421']);
  assert.deepEqual(findIds('Magnola'), ['250421']);
  assert.deepEqual(findIds('Dimond AAA'), ['251476', '260235']);
  assert.deepEqual(findIds('Submital AAA waiting'), ['251476']);
  // 2-edit tolerance on long words (>= 8 chars, matching first letter)
  assert.deepEqual(findIds('Restarunt'), ['260301']);

  // Project IDs stay strict — an off-by-one digit never matches another project
  assert.deepEqual(findIds('251477'), []);
  assert.deepEqual(findIds('260309'), []);

  // Direct apostrophe-folded match ("Maggie's") outranks fuzzy match ("Magpies") for "Maggies"
  const maggieScore = scoreProjectForPicker(projects[0], 'Maggies');
  const magpieScore = scoreProjectForPicker(projects[1], 'Maggies');
  assert.ok(maggieScore < magpieScore, `expected ${maggieScore} < ${magpieScore}`);

  // Fuzzy highlighting marks the misspelled word cleanly
  const fuzzyFrag = highlightText("Maggie's Restaurant", parseProjectSearchQuery('Magies'));
  assert.deepEqual(
    fuzzyFrag.children.filter((c) => c.tagName === 'MARK').map((c) => c.textContent),
    ["Maggie's"]
  );
});
