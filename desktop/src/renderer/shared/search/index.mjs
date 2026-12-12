import {Fuse, pinyin} from './vendor.mjs';

const HAN = /\p{Script=Han}/u;
const LATIN_QUERY = /^[a-z0-9 ]+$/;
const SPELLING_TOLERANCE = 0.2;

export function normalizeSearchText(value) {
  return String(value ?? '').normalize('NFKC').trim().toLowerCase().replace(/\s+/g, ' ');
}

export function normalizeStageSearch(value) {
  return normalizeSearchText(value).replaceAll('\\', '/').replace(/\.json$/, '');
}

function uniqueValues(values, normalize) {
  return [...new Set((Array.isArray(values) ? values : [values]).map(normalize).filter(Boolean))];
}

function transliterate(text, cache) {
  if (!cache.has(text)) {
    const compact = value => value.replace(/[^a-z0-9]/gi, '').toLowerCase();
    const full = compact(pinyin(text, {toneType:'none'}));
    const initials = compact(pinyin(text, {toneType:'none', pattern:'first'}));
    cache.set(text, {full, initials});
  }
  return cache.get(text);
}

// Literal identifiers and labels are kept apart from generated search terms so
// a phonetic or fuzzy match can be suggested without becoming an exact match.
export function createSearchIndex(rows, fields, {normalize = normalizeSearchText} = {}) {
  const entries = Object.entries(fields);
  const fuzzyFields = [];
  const phonetics = new Map();
  for (const [key, field] of entries) {
    if (field.weight) fuzzyFields.push({name:key, weight:field.weight});
    if (field.pinyin) fuzzyFields.push({name:`${key}Pinyin`, weight:field.weight * 0.4},
      {name:`${key}Initials`, weight:field.weight * 0.18});
  }
  const documents = rows.map((row, index) => {
    const document = {index};
    for (const [key, field] of entries) {
      document[key] = uniqueValues(field.values(row), normalize);
      if (!field.pinyin) continue;
      const converted = document[key].filter(value => HAN.test(value)).map(value => transliterate(value, phonetics));
      document[`${key}Pinyin`] = uniqueValues(converted.map(value => value.full), normalize);
      document[`${key}Initials`] = uniqueValues(converted.map(value => value.initials), normalize);
    }
    return document;
  });
  let engine;

  function exact(input) {
    const query = normalize(input);
    if (!query) return [];
    const identifiers = [], literals = [];
    for (const document of documents) {
      if (entries.some(([key, field]) => field.priority && document[key].includes(query))) {
        identifiers.push(rows[document.index]);
      } else if (entries.some(([key]) => document[key].includes(query))) {
        literals.push(rows[document.index]);
      }
    }
    return identifiers.length ? identifiers : literals;
  }

  function search(input, {limit = Infinity, preserveOrder = false} = {}) {
    const query = normalize(input);
    if (!query) return rows.slice(0, limit);
    const compact = LATIN_QUERY.test(query) ? query.replaceAll(' ', '') : '';
    const matches = new Map();

    function add(index, rank, score) {
      const previous = matches.get(index);
      if (!previous || rank < previous.rank || (rank === previous.rank && score < previous.score)) {
        matches.set(index, {index, rank, score});
      }
    }

    for (const document of documents) {
      for (const [key, field] of entries) {
        const values = document[key], score = -(field.weight ?? 0);
        if (values.includes(query)) add(document.index, field.priority ? 0 : 1, score);
        else if (values.some(value => value.startsWith(query))) add(document.index, 3, score);
        else if (values.some(value => value.includes(query))) add(document.index, 4, score);
        if (!compact || !field.pinyin) continue;
        const full = document[`${key}Pinyin`], initials = document[`${key}Initials`];
        if (full.includes(compact)) add(document.index, 2, score);
        else if (initials.includes(compact)) add(document.index, 2, score * 0.5);
        else if (full.some(value => value.includes(compact)) || initials.some(value => value.includes(compact))) {
          add(document.index, 5, score);
        }
      }
    }

    if (matches.size < documents.length && (preserveOrder || matches.size < limit) && fuzzyFields.length && query.length >= 3) {
      engine ??= new Fuse(documents, {keys:fuzzyFields, includeScore:true, threshold:SPELLING_TOLERANCE, ignoreLocation:true});
      const fuzzyQuery = compact && compact !== query
        ? {$or:fuzzyFields.map(({name}) => ({[name]:/Pinyin$|Initials$/.test(name) ? compact : query}))}
        : query;
      for (const {item, score} of engine.search(fuzzyQuery)) add(item.index, 6, score);
    }

    const ordered = [...matches.values()].sort(preserveOrder
      ? (a, b) => a.index - b.index
      : (a, b) => a.rank - b.rank || a.score - b.score || a.index - b.index);
    return ordered.slice(0, limit).map(({index}) => rows[index]);
  }

  return {exact, search};
}
