// XSS regression tests (Y1) for the HTML the frontend builds from user
// input and model output.
//
// The real functions are cut out of the page scripts by name and run
// against stub elements; no browser or dependencies:
//   node --test tests/frontend/xss.test.mjs
// (also run from pytest by tests/test_frontend_auth.py).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const ROOT = new URL('../../', import.meta.url);
const PAGES = ['app.js', 'documents.js', 'map.js', 'notes.js', 'profile.js', 'search.js', 'sozluk.js'];

// Hostile values: break out of text, double- and single-quoted attributes.
const PAYLOADS = [
    '<img src=x onerror=alert(1)>',
    '"><img src=x onerror=alert(1)>',
    "' onmouseover='alert(1)",
    '" autofocus onfocus="alert(1)',
    '</span><script>alert(1)</script>',
    '&lt;already-escaped&gt; & "quotes" \'apos\'',
];

function source(file) {
    return readFileSync(new URL(file, ROOT), 'utf8');
}

// Text of `function name(...) {...}` in src, found by brace matching that
// skips strings, template literals, comments and regex literals.
function extractFunction(src, name) {
    const start = src.search(new RegExp(`function ${name}\\s*\\(`));
    assert.ok(start !== -1, `function ${name} not found`);
    let i = src.indexOf('{', start);
    let depth = 0;
    const stack = [];
    let prev = '';
    for (; i < src.length; i++) {
        const ch = src[i];
        const mode = stack[stack.length - 1];
        if (mode === '`') {
            if (ch === '\\') { i++; continue; }
            if (ch === '`') { stack.pop(); continue; }
            if (ch === '$' && src[i + 1] === '{') { stack.push('${'); depth++; i++; }
            continue;
        }
        if (mode === "'" || mode === '"' || mode === '/') {
            if (ch === '\\') { i++; continue; }
            if (mode === '/' && ch === '[') { stack.push('['); continue; }
            if (ch === mode) stack.pop();
            continue;
        }
        if (mode === '[') {
            if (ch === '\\') { i++; continue; }
            if (ch === ']') stack.pop();
            continue;
        }
        if (ch === '/' && src[i + 1] === '/') { i = src.indexOf('\n', i); continue; }
        if (ch === '/' && src[i + 1] === '*') { i = src.indexOf('*/', i) + 1; continue; }
        if (ch === "'" || ch === '"' || ch === '`') { stack.push(ch); continue; }
        if (ch === '/' && /[=(,:!&|?{};\n]$/.test(prev)) { stack.push('/'); continue; }
        if (ch === '{') depth++;
        if (ch === '}') {
            depth--;
            if (mode === '${' && depth >= 0) { stack.pop(); }
            if (depth === 0) return src.slice(start, i + 1);
        }
        if (!/\s/.test(ch)) prev = ch;
    }
    throw new Error(`unbalanced function ${name}`);
}

function load(file, names, prelude = '', params = {}) {
    const src = source(file);
    const body = `${prelude}\n${names.map((n) => extractFunction(src, n)).join('\n')}\nreturn { ${names.join(', ')} };`;
    return new Function(...Object.keys(params), body)(...Object.values(params));
}

// Every tag in the HTML must be well formed, with double-quoted attribute
// values free of quotes and angle brackets, and no event-handler or
// script/img tags that did not come from the template itself.
const TAG = /<\/?([a-zA-Z][a-zA-Z0-9]*)((?:\s+[a-zA-Z_:][-a-zA-Z0-9_:.]*(?:="[^"<>]*")?)*)\s*\/?>/g;

function assertSafeHtml(html, allowedTags) {
    const stripped = html.replace(TAG, (whole, tag, attrs) => {
        assert.ok(allowedTags.includes(tag.toLowerCase()), `unexpected <${tag}> in: ${html}`);
        for (const [, attr] of attrs.matchAll(/\s+([^\s=]+)(?:="[^"]*")?/g)) {
            assert.ok(!/^on/i.test(attr), `event handler attribute ${attr} in: ${html}`);
            assert.ok(attr !== 'autofocus', `injected attribute ${attr} in: ${html}`);
        }
        return '';
    });
    // Whatever is left is text: no raw markup characters may survive.
    assert.ok(!/[<>]/.test(stripped), `raw markup outside tags in: ${html}`);
}

// ----------------------------------------------------------------------
// escapeHtml (all pages)
// ----------------------------------------------------------------------

for (const file of PAGES) {
    test(`${file}: escapeHtml escapes text and both quote kinds`, () => {
        const { escapeHtml } = load(file, ['escapeHtml']);
        assert.equal(
            escapeHtml(`<a href="x" title='y'>&</a>`),
            '&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;&lt;/a&gt;'
        );
        assert.equal(escapeHtml(null), '');
        assert.equal(escapeHtml(undefined), '');
        assert.equal(escapeHtml(''), '');
        assert.equal(escapeHtml(42), '42');
        assert.equal(escapeHtml(0), '0');
        assert.equal(escapeHtml("İstanbul'a"), 'İstanbul&#39;a');
        for (const payload of PAYLOADS) {
            assertSafeHtml(`<span title="${escapeHtml(payload)}" data-x='${escapeHtml(payload)}'>${escapeHtml(payload)}</span>`
                .replace(/'([^']*)'/g, '"$1"'), ['span']);
            assert.ok(!/["'<>]/.test(escapeHtml(payload)));
        }
    });
}

// ----------------------------------------------------------------------
// app.js: translation text with guess markers and entity highlighting
// ----------------------------------------------------------------------

const APP_RENDER = [
    'escapeHtml', 'escapeRegExp', 'turkishCaseInsensitiveSource', 'partitionSentencesRaw',
    'splitGuessSegments', 'wrapPlainText', 'buildEntityAlternationSource',
    'highlightEntitiesInSegment', 'renderSentenceSpansHtml', 'extractEntityCandidates',
    'buildEntityIndex', 'renderTagListHtml', 'miniBoxHtml',
];

function appRender() {
    const src = source('app.js');
    // partitionSentencesRaw may call helpers defined next to it.
    const extra = ['splitIntoSentences'].filter((n) => new RegExp(`function ${n}\\s*\\(`).test(src)
        && extractFunction(src, 'partitionSentencesRaw').includes(`${n}(`));
    return load('app.js', [...APP_RENDER, ...extra]);
}

test('app.js: model output in translation columns cannot inject markup', () => {
    const app = appRender();
    for (const payload of PAYLOADS) {
        const text = `Ahmed Paşa İstanbul'a vardı. **${payload}** sonra ${payload}. Son.`;
        const entities = app.buildEntityIndex({
            people: ['Ahmed Paşa', payload],
            places: ["İstanbul"],
            concepts: [payload],
        });
        const plain = app.renderSentenceSpansHtml(text, null, { clickableGuesses: true, field: 'trans' });
        const highlighted = app.renderSentenceSpansHtml(text, entities, { clickableGuesses: true, field: 'trans' });
        assertSafeHtml(plain, ['span', 'strong']);
        assertSafeHtml(highlighted, ['span', 'strong']);
    }
});

test('app.js: entity highlighting still works with apostrophes', () => {
    const app = appRender();
    const entities = app.buildEntityIndex({ people: ['Ahmed Paşa'], places: ['İstanbul'] });
    const html = app.renderSentenceSpansHtml("Ahmed Paşa İstanbul'a vardı.", entities, {});
    assert.match(html, /<span class="entity-tag entity-person" data-entity="Ahmed Paşa" data-type="person">Ahmed Paşa<\/span>/);
    assert.match(html, /<span class="entity-tag entity-place" data-entity="İstanbul" data-type="place">İstanbul<\/span>/);
    assert.ok(html.includes('&#39;a vardı.'));
});

test('app.js: guess markers are still rendered as <strong>', () => {
    const app = appRender();
    const html = app.renderSentenceSpansHtml('Bir **tahmin** var.', null, { clickableGuesses: true, field: 'ocr' });
    assert.match(html, /<strong class="guess-marker uncertain-word" data-word-idx="0" data-word-field="ocr">tahmin<\/strong>/);
});

test('app.js: analysis tag lists and mini boxes escape model output', () => {
    const app = appRender();
    for (const payload of PAYLOADS) {
        assertSafeHtml(app.renderTagListHtml([payload, { name: payload, role: 'x' }]), ['div', 'span', 'p']);
        assertSafeHtml(app.miniBoxHtml(payload, payload, true), ['div']);
    }
});

// ----------------------------------------------------------------------
// Navbar search (app.js, map.js, notes.js, profile.js)
// ----------------------------------------------------------------------

for (const file of ['app.js', 'map.js', 'notes.js', 'profile.js']) {
    test(`${file}: navbar search results escape documents and the query`, () => {
        const { renderDocsSectionHtml, renderDictSectionHtml } = load(
            file, ['escapeHtml', 'renderDocsSectionHtml', 'renderDictSectionHtml']
        );
        for (const payload of PAYLOADS) {
            const docs = [{ id: payload, thumbnail_url: `https://x.invalid/a.png${payload}`, title: payload }];
            const html = renderDocsSectionHtml(docs, payload) + renderDictSectionHtml([{ word: payload, definition: payload }]);
            assertSafeHtml(html, ['div', 'button', 'span', 'img', 'a', 'strong']);
        }
    });
}

// ----------------------------------------------------------------------
// documents.js
// ----------------------------------------------------------------------

function stubElement() {
    return { innerHTML: '', style: {}, value: '', classList: { toggle() {}, add() {}, remove() {} } };
}

function documentsPage(docs, typeFilter) {
    const elements = {
        documentsList: stubElement(), docsPagination: stubElement(), docSearchInput: stubElement(),
        docFilterActiveDot: stubElement(), docTypeFilterActiveDot: stubElement(),
        docFilterTypeList: stubElement(), docTypeFilterTypeList: stubElement(),
    };
    const page = load(
        'documents.js',
        ['escapeHtml', 'renderPagination', 'renderDocumentsList', 'buildTypeFilterMenu',
            '_renderDocDetailImageCol', '_renderDocDetailTagList', '_renderDocDetailTranslationRow',
            '_renderDocDetailAnalysisCard'],
        `let allDocs = DOCS; let currentTypeFilter = TYPE; let currentSort = 'date-desc';
         let currentPage = 1; const DOCS_PER_PAGE = 12;`,
        { ...elements, DOCS: docs, TYPE: typeFilter }
    );
    return { page, elements };
}

function hostileDoc(payload) {
    return {
        id: payload, filename: payload, title: payload, summary: payload, document_type: payload,
        thumbnail_url: `https://x.invalid/t.png${payload}`, download_url: 'https://x.invalid/d',
        uploaded_at: '2026-01-01T00:00:00Z',
    };
}

const DOC_TAGS = ['div', 'span', 'img', 'button', 'p', 'h3', 'h4', 'ul', 'li', 'br'];

test('documents.js: document cards and type filter menu escape stored values', () => {
    for (const payload of PAYLOADS) {
        const { page, elements } = documentsPage([hostileDoc(payload)], null);
        page.renderDocumentsList();
        page.buildTypeFilterMenu();
        assertSafeHtml(elements.documentsList.innerHTML, DOC_TAGS);
        assertSafeHtml(elements.docFilterTypeList.innerHTML, DOC_TAGS);
    }
});

test('documents.js: empty-result message escapes the selected document type', () => {
    for (const payload of PAYLOADS) {
        const { page, elements } = documentsPage([], payload);
        page.renderDocumentsList();
        assertSafeHtml(elements.documentsList.innerHTML, ['p']);
    }
});

test('documents.js: detail view escapes model analysis', () => {
    for (const payload of PAYLOADS) {
        const { page } = documentsPage([], null);
        const data = {
            ocr: payload, trans_modern: payload, trans_en: payload, summary: payload,
            document_type: payload, period_estimate: payload, style: payload, confidence: payload,
            key_points: [payload], people: [payload], script_type: payload, script_purpose: payload,
            date_hijri: payload, date_gregorian: payload,
        };
        const html = page._renderDocDetailImageCol(hostileDoc(payload), '')
            + page._renderDocDetailTranslationRow(data)
            + page._renderDocDetailAnalysisCard(data);
        assertSafeHtml(html, DOC_TAGS);
    }
});

// ----------------------------------------------------------------------
// search.js, sozluk.js
// ----------------------------------------------------------------------

test('search.js: result rows escape stored values', () => {
    for (const payload of PAYLOADS) {
        const searchResultsList = stubElement();
        const { renderResults } = load('search.js', ['escapeHtml', 'renderResults'], '', { searchResultsList });
        renderResults([{ ...hostileDoc(payload), place: payload, script_type: payload }]);
        assertSafeHtml(searchResultsList.innerHTML, ['div', 'span', 'img']);
    }
});

function sozluk(query) {
    const src = source('sozluk.js');
    const names = ['escapeHtml', 'escapeRegExp', 'highlightAndEscape', 'splitSenses', 'splitCompoundParts',
        'extractLeadingTag', 'renderSensesHtml', 'entryToHtml'];
    const helpers = [...src.matchAll(/^function (\w+)\s*\(/gm)].map((m) => m[1])
        .filter((n) => !names.includes(n) && names.some((m) => extractFunction(src, m).includes(`${n}(`)));
    const prelude = [...src.matchAll(/^const (ABBR\w*|\w*_MAP|\w*ABBREV\w*)\s*=/gm)]
        .map((m) => {
            const from = m.index;
            const end = src.indexOf(';\n', from);
            return src.slice(from, end + 1);
        }).join('\n');
    return load('sozluk.js', [...names, ...helpers], `${prelude}\nlet currentSearchQuery = QUERY;`, { QUERY: query });
}

test('sozluk.js: entries escape dictionary data and the search query', () => {
    for (const payload of PAYLOADS) {
        const page = sozluk(payload);
        const html = page.entryToHtml({ word: payload, definition: `${payload} 1.bir ${payload}. 2.iki.` });
        assertSafeHtml(html, ['div', 'span', 'mark']);
    }
});

test('sozluk.js: highlighting matches apostrophes and never splits entities', () => {
    assert.equal(
        sozluk("Allah'ın").highlightAndEscape("Allah'ın yardımı"),
        '<mark class="sozluk-highlight">Allah&#39;ın</mark> yardımı'
    );
    assert.equal(sozluk('39').highlightAndEscape("a'39"), 'a&#39;<mark class="sozluk-highlight">39</mark>');
    assert.equal(sozluk('amp').highlightAndEscape('a & b'), 'a &amp; b');
    assert.equal(sozluk('gemi').highlightAndEscape('Gemi, sefine'), '<mark class="sozluk-highlight">Gemi</mark>, sefine');
});
