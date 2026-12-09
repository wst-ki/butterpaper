// Render live Zotero citation clusters and bibliography with citeproc.js.
const fs = require('node:fs');
const vm = require('node:vm');

const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const context = vm.createContext({console});
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);

const items = {};
for (const field of input.citations) {
  for (const item of field.citationItems) {
    items[String(item.id)] = {...item.itemData, id: String(item.id)};
  }
}

const sys = {
  retrieveLocale: language => input.locales[language] || input.locales['en-US'],
  retrieveItem: id => {
    if (!items[id]) throw new Error(`Missing item ${id}`);
    return items[id];
  },
};

const locale = input.locale || 'zh-CN';
const engine = new context.CSL.Engine(sys, input.style, locale);
engine.setOutputFormat('html');

const pre = [];
const rendered = [];
for (const field of input.citations) {
  const cite = JSON.parse(JSON.stringify(field));
  cite.properties = {noteIndex: 0, unsorted: Boolean(field.properties && field.properties.unsorted)};
  for (const item of cite.citationItems) {
    item.id = String(item.id);
  }
  const result = engine.processCitationCluster(cite, pre, []);
  for (const update of result[1]) {
    rendered[update[0]] = update[1];
  }
  pre.push([cite.citationID, 0]);
}

const bibliography = engine.makeBibliography();
if (rendered.length !== input.citations.length || rendered.some(x => !x) || !bibliography) {
  throw new Error('Citation rendering was incomplete');
}

process.stdout.write(JSON.stringify({
  citations: rendered,
  bibliography: bibliography[1],
  entry_ids: bibliography[0].entry_ids,
  engine_version: context.CSL.PROCESSOR_VERSION,
}));
