// Drafts stay in memory. Only save() writes the snapshot captured by that click.
export class LayerDraftStore {
  constructor(write, onChange = () => {}) {
    this.write = write; this.onChange = onChange;
    this.saved = new Map(); this.current = new Map(); this.pending = new Map();
    this.operation = null; this.error = null;
  }
  get dirtyCount() { return this.pending.size; }
  get busy() { return this.operation !== null; }
  register(key, entry) {
    const copy = JSON.parse(JSON.stringify(entry));
    this.current.set(key, copy); this.saved.set(key, JSON.stringify(copy.state));
    this.pending.delete(key); this.onChange();
  }
  refresh(key) {
    const entry = this.current.get(key);
    if (JSON.stringify(entry.state) === this.saved.get(key)) this.pending.delete(key);
    else this.pending.set(key, entry);
  }
  change(key, entry) {
    this.current.set(key, JSON.parse(JSON.stringify(entry)));
    this.refresh(key); this.error = null; this.onChange();
  }
  save() {
    if (this.operation) return this.operation;
    if (!this.pending.size) return Promise.resolve();
    const batch = [...this.pending].map(([key, entry]) => [key, JSON.parse(JSON.stringify(entry))]);
    this.error = null;
    this.operation = Promise.resolve().then(async () => {
      for (const [key, entry] of batch) {
        await this.write(key, entry);
        this.saved.set(key, JSON.stringify(entry.state));
        this.refresh(key); this.onChange();
      }
    }).catch(error => { this.error = error; throw error; }).finally(() => {
      this.operation = null; this.onChange();
    });
    this.onChange(); return this.operation;
  }
}

export class History {
  constructor(){this.past=[];this.future=[];}
  record(before){
    this.past.push(before);
    if(this.past.length>80)this.past.shift();
    this.future.length=0;
  }
  undo(current){this.future.push(current);return this.past.pop();}
  redo(current){this.past.push(current);return this.future.pop();}
}
