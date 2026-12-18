import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.symbol.*;
import java.io.*;

// revfacts sync-rea, Ghidra headless backend. Idempotent, delta-only.
// args: names.tsv comments.tsv marks.tsv conflicts-out.tsv prefix dry(0|1) legacy-prefixes(comma list, may be empty)
//   names.tsv    address <TAB> name (prefix already applied)
//   comments.tsv tag <TAB> address <TAB> text   (appended to the PRE comment; skipped when the tag is already there)
//   marks.tsv    address <TAB> label            (NOTE bookmark, category "revfacts")
// A name already held by the address that is neither a Ghidra default (FUN_, DAT_, ...) nor starts with the prefix is a
// conflict: it is kept and written to conflicts-out.
public class RfSync extends GhidraScript {
  static boolean isDefault(String n) {
    return n.matches("^(FUN|DAT|LAB|SUB|PTR|UNK|EXT|thunk_FUN|switchD|caseD)_.*") || n.matches("^(s|u|BYTE|WORD|DWORD|QWORD|FLOAT|DOUBLE)_.*");
  }
  public void run() throws Exception {
    String[] a = getScriptArgs();
    String prefix = a[4]; boolean dry = a[5].equals("1");
    String[] legacy = a.length > 6 && !a[6].isEmpty() ? a[6].split(",") : new String[0];
    int add = 0, same = 0, bad = 0, conf = 0, cm = 0, cmSkip = 0, bm = 0;
    PrintWriter cw = new PrintWriter(new FileWriter(a[3]));
    String line; BufferedReader br = new BufferedReader(new FileReader(a[0]));
    while ((line = br.readLine()) != null) {
      String[] c = line.split("\t", -1); if (c.length < 2) continue;
      Address ad = addr(c[0]); if (ad == null) { bad++; continue; }
      Function f = getFunctionAt(ad); Symbol s = getSymbolAt(ad);
      String cur = f != null ? f.getName() : (s != null ? s.getName() : null);
      if (c[1].equals(cur)) { same++; continue; }
      if (cur != null && !isDefault(cur) && !cur.startsWith(prefix) && !hasAny(cur, legacy)) { conf++; cw.println(c[0] + "\t" + cur + "\t" + c[1]); continue; }
      if (!dry) { if (f != null) f.setName(c[1], SourceType.USER_DEFINED); else createLabel(ad, c[1], true, SourceType.USER_DEFINED); }
      add++;
    }
    br.close(); br = new BufferedReader(new FileReader(a[1]));
    Listing l = currentProgram.getListing();
    while ((line = br.readLine()) != null) {
      String[] c = line.split("\t", -1); if (c.length < 3) continue;
      Address ad = addr(c[1]); if (ad == null) continue;
      String old = l.getComment(CodeUnit.PRE_COMMENT, ad);
      if (old != null && old.contains(c[0])) { cmSkip++; continue; }
      if (!dry) l.setComment(ad, CodeUnit.PRE_COMMENT, (old == null ? "" : old + "\n") + c[0] + " " + c[2]);
      cm++;
    }
    br.close(); br = new BufferedReader(new FileReader(a[2]));
    BookmarkManager bmg = currentProgram.getBookmarkManager();
    while ((line = br.readLine()) != null) {
      String[] c = line.split("\t", -1); if (c.length < 2) continue;
      Address ad = addr(c[0]); if (ad == null) continue;
      Bookmark b = bmg.getBookmark(ad, BookmarkType.NOTE, "revfacts");
      if (b != null && b.getComment().equals(c[1])) continue;
      if (!dry) bmg.setBookmark(ad, BookmarkType.NOTE, "revfacts", c[1]);
      bm++;
    }
    cw.close();
    println("RFSYNC" + (dry ? " DRY-RUN" : "") + " names_changed=" + add + " names_already=" + same + " conflicts=" + conf + " bad_addr=" + bad
      + " comments_new=" + cm + " comments_already=" + cmSkip + " bookmarks_changed=" + bm);
  }
  static boolean hasAny(String n, String[] ps) { for (String p : ps) if (n.startsWith(p)) return true; return false; }
  Address addr(String s) {
    try { Address ad = toAddr(s); return (ad != null && currentProgram.getMemory().contains(ad)) ? ad : null; } catch (Exception e) { return null; }
  }
}
