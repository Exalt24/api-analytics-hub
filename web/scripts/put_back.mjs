// What the mutation check writes to a file once a fault's tests have run. The old text goes back only over the text the check itself wrote: a file
// edited in the meantime keeps its edit, and only the fault is taken out of it.
export function putBack(now, { before, after, edits }) {
  if (now === after) return { text: before, note: "" };
  let text = now.replace(/\r\n/g, "\n");
  for (const ed of [...edits].reverse()) {
    if (ed.replace === "" || text.split(ed.replace).length !== 2) {
      return { text: now, note: "it was edited while a fault was planted in it, and the fault could not be taken out by itself: compare it with git diff" };
    }
    text = text.replace(ed.replace, () => ed.find);
  }
  return { text, note: "it was edited while a fault was planted in it: the fault was taken out and the edit kept" };
}
