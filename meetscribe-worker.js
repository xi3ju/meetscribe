"use strict";
/* ================================================================
   MeetScribe analysis — pure functions (no DOM, no network).
   TRACEN: heavy transcript work runs off the main thread.

   Dual use, single source of truth:
   - Loaded as a classic <script>, it defines the globals the page
     uses (parseTranscript, analyzeMeeting, answerQuestion, ...).
   - Loaded as a Web Worker, it answers {analyze, parse, ask}
     messages with the same functions, so large transcripts never
     freeze the UI. If workers are unavailable the page falls
     back to calling these functions directly.
   ================================================================ */

function uid(){ return "m" + Date.now().toString(36) + Math.random().toString(36).slice(2,8); }
function fmtTime(sec){
  sec = Math.max(0, Math.floor(sec || 0));
  var h = Math.floor(sec/3600), m = Math.floor((sec%3600)/60), s = sec%60;
  function p(n){ return (n<10?"0":"") + n; }
  return h > 0 ? h + ":" + p(m) + ":" + p(s) : p(m) + ":" + p(s);
}

/* ---------------- text NLP helpers ---------------- */
var STOPWORDS = {};
("a,an,the,and,or,but,if,then,else,when,while,because,since,although,though,however,whether,instead,rather,either,neither,of,at,by,for,with,about,against,between,into,through,during,before,after,above,below,to,from,up,down,in,out,on,off,over,under,again,further,once,here,there,all,any,both,each,few,more,most,other,some,such,no,nor,not,only,own,same,so,than,too,very,can,will,just,should,now,i,me,my,we,our,you,your,he,him,his,she,her,it,its,they,them,their,this,that,these,those,am,is,are,was,were,be,been,being,have,has,had,having,do,does,did,doing,would,could,shall,may,might,must,let,lets,us,im,ive,id,ill,youve,weve,theyre,dont,cant,wont,isnt,arent,wasnt,yeah,yes,okay,ok,right,well,like,really,actually,probably,maybe,basically,going,get,got,one,also,think,know,see,look,make,sure,everyone,everybody,something,anything,thing,things,way,lot,bit,back,even,still,already,yet,much,many,per,via,etc,across,within,toward,towards,upon,along,among,onto"
).split(",").forEach(function(w){ STOPWORDS[w] = true; });

function contentWords(text){
  return String(text || "").toLowerCase().replace(/[^a-z0-9\s'-]/g, " ").split(/\s+/)
    .filter(function(w){ return w.length > 2 && !STOPWORDS[w] && !/^\d+$/.test(w); });
}
function splitSentences(text){
  var clean = String(text || "").replace(/\s+/g, " ").trim();
  if (!clean) return [];
  var parts = clean.match(/[^.!?]+[.!?]+["')\]]*\s*|[^.!?]+$/g) || [clean];
  return parts.map(function(s){ return s.trim(); }).filter(function(s){ return s.length > 1; });
}

/* ---------------- transcript parsing ----------------
   Accepts:
     [00:12] Priya: text      00:12 Priya: text      Priya: text
     [00:12] text             plain paragraphs / sentences
   Returns { speakers:[{id,name}], segments:[{id,start,speakerId,text}] } */
function parseTranscript(raw){
  var speakers = [], speakerByName = {};
  function speakerIdFor(name){
    name = (name || "Speaker 1").trim().replace(/\s+/g, " ");
    if (!speakerByName[name.toLowerCase()]){
      var sp = { id: "sp" + (speakers.length + 1) + "_" + Math.random().toString(36).slice(2,6), name: name };
      speakers.push(sp); speakerByName[name.toLowerCase()] = sp.id;
    }
    return speakerByName[name.toLowerCase()];
  }
  var segments = [];
  var lines = String(raw || "").split(/\r?\n/);
  var pendingText = [];
  var lastEnd = 0;

  function wordsDuration(text){ return Math.max(2, Math.round(contentWords(text).length / 2.4) + 2); }
  function flushPending(){
    if (!pendingText.length) return;
    var text = pendingText.join(" ").trim(); pendingText = [];
    if (!text) return;
    var sents = splitSentences(text);
    var chunk = "";
    sents.forEach(function(s, i){
      chunk = chunk ? chunk + " " + s : s;
      if (chunk.split(/\s+/).length >= 28 || i === sents.length - 1){
        segments.push({ id: uid(), start: lastEnd, speakerId: speakerIdFor("Speaker 1"), text: chunk });
        lastEnd += wordsDuration(chunk); chunk = "";
      }
    });
  }
  function parseStamp(h, m, s){ return (parseInt(h,10)||0) * 3600 + (parseInt(m,10)||0) * 60 + (parseInt(s,10)||0); }

  var stampRe = /^\s*\[?(\d{1,2}):(\d{2})(?::(\d{2}))?\]?\s*(?:[-–—]\s*)?(.*)$/;
  var speakerRe = /^([A-Z][A-Za-z0-9 .'_-]{0,38}?|Speaker\s*\d+)\s*:\s*(.+)$/;

  lines.forEach(function(line){
    var t = line.trim();
    if (!t) { flushPending(); return; }
    var start = null, rest = t;
    var sm = t.match(stampRe);
    if (sm && /^\s*\[?\d/.test(t)) { start = parseStamp(sm[3] !== undefined ? sm[1] : 0, sm[3] !== undefined ? sm[2] : sm[1], sm[3] !== undefined ? sm[3] : sm[2]); rest = sm[4] || ""; }
    var spm = rest.match(speakerRe);
    if (spm && spm[2].trim()){
      flushPending();
      var st = (start !== null) ? start : lastEnd;
      segments.push({ id: uid(), start: st, speakerId: speakerIdFor(spm[1]), text: spm[2].trim() });
      lastEnd = st + wordsDuration(spm[2]);
    } else if (start !== null && rest){
      flushPending();
      segments.push({ id: uid(), start: start, speakerId: speakerIdFor("Speaker 1"), text: rest });
      lastEnd = start + wordsDuration(rest);
    } else {
      pendingText.push(t);
    }
  });
  flushPending();
  if (!speakers.length) speakerIdFor("Speaker 1");
  segments.sort(function(a,b){ return a.start - b.start; });
  return { speakers: speakers, segments: segments };
}

/* ---------------- grounded analysis ---------------- */
var DECISION_RES = [
  /\bwe\s+(?:have\s+)?(?:decided|agreed|approved|chose|chosen|selected|confirmed|finalised|finalized)\b/i,
  /\bi\s+(?:have\s+)?(?:decided|agree|approve)\b/i,
  /\bdecision\s*[:\-]/i, /\bfinal\s+decision\b/i, /\bit(?:'s| is)\s+(?:decided|agreed|final)\b/i,
  /\blet'?s\s+go\s+with\b/i, /\bwe'?ll\s+go\s+with\b/i, /\bwe\s+will\s+go\s+with\b/i,
  /\bagreed\s+(?:to|that|on)\b/i, /\bwe\s+are\s+going\s+with\b/i, /\bgoing\s+ahead\s+with\b/i,
  /\bapproved\s+(?:the|to)\b/i, /\bsign(?:ed)?\s+off\b/i
];
var QUESTION_RES = [
  /\?\s*$/, /\bopen\s+question\b/i, /\bnot\s+sure\b/i, /\bunsure\b/i, /\bunclear\b/i,
  /\bneed\s+to\s+figure\s+out\b/i, /\bwe\s+don'?t\s+know\b/i, /\bdo\s+not\s+know\b/i,
  /\bhaven'?t\s+decided\b/i, /\bhave\s+not\s+decided\b/i, /\bstill\s+(?:open|undecided|unknown)\b/i,
  /\btbd\b/i, /\bto\s+be\s+(?:decided|confirmed|determined)\b/i, /\bunresolved\b/i, /\bpark\s+that\b/i
];
var DUE_RE = /\b(?:by|before|due(?:\s+on)?|no\s+later\s+than)\s+((?:next\s+|this\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)|tomorrow|today|tonight|end\s+of\s+(?:the\s+)?(?:week|month|day|quarter)|next\s+week|this\s+week|(?:january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}(?:st|nd|rd|th)?|\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:january|february|march|april|may|june|july|august|september|october|november|december)|\d{4}-\d{2}-\d{2}|\d{1,2}\/\d{1,2}(?:\/\d{2,4})?)/i;
var IMPERATIVE_VERBS = "send,prepare,create,update,write,draft,review,schedule,book,arrange,share,upload,publish,fix,check,confirm,email,call,setup,set,build,test,design,finish,complete,investigate,follow,present,deploy,release,document,circulate,coordinate,organise,organize,plan,analyse,analyze,verify,finalise,finalize".split(",");
var ACTION_HINT_RE = /\b(will|shall|needs?\s+to|has\s+to|have\s+to|should|must|action\s*item|to-?do|assigned\s+to|responsible\s+for|please)\b/i;

function findDueDate(sentence){
  var m = sentence.match(DUE_RE);
  if (m) return m[0].replace(/\s+/g, " ").trim();
  var t = sentence.match(/\b(tomorrow|tonight|today)\b/i);
  if (t && /\bwill\b/i.test(sentence)) return t[1].toLowerCase();
  return null;
}
function sentenceItems(meeting){
  var items = [];
  meeting.segments.forEach(function(seg, si){
    splitSentences(seg.text).forEach(function(s){
      items.push({ text: s, start: seg.start, segIndex: si, speakerId: seg.speakerId, segId: seg.id });
    });
  });
  return items;
}
function speakerName(meeting, id){
  for (var i = 0; i < meeting.speakers.length; i++) if (meeting.speakers[i].id === id) return meeting.speakers[i].name;
  return "Speaker";
}
function looksLikeName(word, meeting){
  if (!/^[A-Z][a-z]{1,20}$/.test(word)) return false;
  var bad = {We:true,The:true,It:true,This:true,That:true,There:true,He:true,She:true,They:true,You:true,But:true,And:true,So:true,If:true,When:true,Then:true,Now:true,Yes:true,No:true,One:true,Our:true,Your:true,Their:true,What:true,How:true,Why:true,Who:true,Let:true,Lets:true,Today:true,Tomorrow:true,Team:true,Everyone:true,Everybody:true,Someone:true,Somebody:true,Anyone:true,Anybody:true,Nobody:true,Everything:true,Something:true,Anything:true,Nothing:true,All:true,Also:true,Just:true,First:true,Next:true,Then:true,Well:true,Okay:true,Great:true,Good:true,Sure:true,Thanks:true,Please:true,Marketing:true,Engineering:true,Design:true,Sales:true,Support:true,Product:true};
  if (bad[word]) return false;
  for (var i = 0; i < meeting.speakers.length; i++){
    var first = meeting.speakers[i].name.split(/\s+/)[0];
    if (first.toLowerCase() === word.toLowerCase()) return true;
  }
  return /^[A-Z][a-z]+$/.test(word); // capitalised name-like token
}

function extractActionItems(meeting, items){
  var out = [], seen = {};
  function add(task, owner, due, item){
    task = task.replace(/\s+/g, " ").trim();
    if (task.length < 8) return;
    var key = task.toLowerCase().slice(0, 80);
    if (seen[key]) return; seen[key] = true;
    out.push({ task: task, owner: owner || null, due: due || null, start: item.start, segIndex: item.segIndex, speakerId: item.speakerId });
  }
  items.forEach(function(item){
    var s = item.text;
    var due = findDueDate(s);
    var m;
    // "Name will ..." / "Name, please ..." / "Name needs to ..."
    if ((m = s.match(/^([A-Z][a-z]+)\s+will\s+(.+)$/)) && looksLikeName(m[1], meeting)) { add(m[2], m[1], due, item); return; }
    if ((m = s.match(/\bassigned\s+to\s+([A-Z][a-z]+)\b[^.]*?[.:\-]\s*(.+)$/i))) { add(m[2], m[1], due, item); return; }
    if ((m = s.match(/\b([A-Z][a-z]+)\s+(?:needs\s+to|has\s+to|should)\s+(.+)$/)) && looksLikeName(m[1], meeting)) { add(m[2], m[1], due, item); return; }
    if ((m = s.match(/^([A-Z][a-z]+),\s*(?:please\s+)?(.+)$/)) && looksLikeName(m[1], meeting) && ACTION_HINT_RE.test(s)) { add(m[2], m[1], due, item); return; }
    // "I will ..." -> owner is the speaker of this segment
    if ((m = s.match(/\bI\s+will\s+(.+)$/i)) || (m = s.match(/\bI'?ll\s+(.+)$/i))) { add(m[1], speakerName(meeting, item.speakerId), due, item); return; }
    // "please <verb> ..." with no named owner
    if ((m = s.match(/\bplease\s+(.+)$/i)) && ACTION_HINT_RE.test(s)) { add(m[1], null, due, item); return; }
    // explicit action item phrasing
    if ((m = s.match(/\baction\s*item\s*[:\-]\s*(.+)$/i))) { add(m[1], null, due, item); return; }
    // someone should / we need to (owner unknown)
    if ((m = s.match(/\b(?:someone|somebody)\s+should\s+(.+)$/i))) { add(m[1], null, due, item); return; }
    if ((m = s.match(/\bwe\s+need\s+to\s+(.+)$/i)) && !/\bfigure\s+out\b/i.test(s)) { add(m[1], null, due, item); return; }
    // sentence starting with an imperative verb
    var first = (s.match(/^[A-Za-z]+/) || [""])[0].toLowerCase();
    if (IMPERATIVE_VERBS.indexOf(first) >= 0 && s.split(/\s+/).length >= 4) { add(s, null, due, item); return; }
  });
  return out;
}

function analyzeMeeting(meeting){
  var items = sentenceItems(meeting);
  var totalWords = 0, freq = {};
  meeting.segments.forEach(function(seg){
    contentWords(seg.text).forEach(function(w){ freq[w] = (freq[w] || 0) + 1; totalWords++; });
  });
  var keywords = Object.keys(freq).sort(function(a,b){ return freq[b] - freq[a]; }).slice(0, 8);
  var duration = meeting.segments.length ? Math.max.apply(null, meeting.segments.map(function(s){ return s.start; })) : 0;

  var decisions = [], questions = [];
  items.forEach(function(item){
    if (DECISION_RES.some(function(re){ return re.test(item.text); }))
      decisions.push({ text: item.text, start: item.start, segIndex: item.segIndex });
    else if (QUESTION_RES.some(function(re){ return re.test(item.text); }))
      questions.push({ text: item.text, start: item.start, segIndex: item.segIndex });
  });
  var actionItems = extractActionItems(meeting, items);
  /* a statement lives in one section only: decisions/questions are not repeated as key points */
  var claimed = {};
  decisions.concat(questions).forEach(function(d){ claimed[d.text] = true; });

  /* key points: score sentences by keyword weight, penalise questions & duplicates */
  var scored = items.map(function(item, idx){
    if (claimed[item.text]) return null;
    var ws = contentWords(item.text);
    if (ws.length < 4) return null;
    if (/\?\s*$/.test(item.text)) return null;
    var score = 0;
    ws.forEach(function(w){ score += Math.min(freq[w] || 0, 6); });
    score = score / Math.sqrt(ws.length);
    if (idx < 3) score += 0.6;                       // opening context matters
    if (ACTION_HINT_RE.test(item.text)) score += 0.4;
    return { item: item, score: score, idx: idx };
  }).filter(Boolean).sort(function(a,b){ return b.score - a.score; });
  var picked = [], usedStarts = {};
  scored.forEach(function(sc){
    if (picked.length >= 5) return;
    var norm = sc.item.text.toLowerCase().replace(/[^a-z0-9 ]/g, "").slice(0, 60);
    if (usedStarts[norm]) return;
    usedStarts[norm] = true; picked.push(sc);
  });
  picked.sort(function(a,b){ return a.idx - b.idx; });
  var keyPoints = picked.map(function(sc){ return { text: sc.item.text, start: sc.item.start, segIndex: sc.item.segIndex }; });

  var overview;
  if (!items.length) {
    overview = "This meeting has no transcript content yet.";
  } else {
    var parts = [];
    parts.push("A " + fmtTime(duration) + " discussion with " + meeting.speakers.length +
      (meeting.speakers.length === 1 ? " speaker" : " speakers") + " across " + meeting.segments.length +
      " segments (" + totalWords + " content words).");
    if (keywords.length) parts.push("Main topics: " + keywords.slice(0, 5).join(", ") + ".");
    var firstSubstantive = items.filter(function(it){ return contentWords(it.text).length >= 6; })[0];
    if (firstSubstantive) parts.push("It opens with: \u201C" + firstSubstantive.text + "\u201D");
    parts.push(decisions.length + (decisions.length === 1 ? " decision" : " decisions") + " and " +
      actionItems.length + (actionItems.length === 1 ? " action item" : " action items") + " were identified in the transcript.");
    overview = parts.join(" ");
  }

  /* follow-up email — built only from extracted items */
  var lines = [];
  lines.push("Subject: Follow-up — " + meeting.title);
  lines.push("");
  lines.push("Hi team,");
  lines.push("");
  lines.push("Thanks for the discussion. Here is the follow-up from \u201C" + meeting.title + "\u201D.");
  if (decisions.length){
    lines.push(""); lines.push("Decisions:");
    decisions.forEach(function(d){ lines.push("- " + d.text + " [" + fmtTime(d.start) + "]"); });
  }
  if (actionItems.length){
    lines.push(""); lines.push("Action items:");
    actionItems.forEach(function(a){
      lines.push("- " + a.task + " — Owner: " + (a.owner || "not stated") + " · Due: " + (a.due || "not stated"));
    });
  }
  if (questions.length){
    lines.push(""); lines.push("Still open:");
    questions.forEach(function(q){ lines.push("- " + q.text); });
  }
  if (!decisions.length && !actionItems.length && !questions.length)
    lines.push("", "No decisions, action items or open questions were stated explicitly in this transcript.");
  lines.push(""); lines.push("Full transcript is attached in the meeting record.");
  lines.push(""); lines.push("— Sent from MeetScribe (generated locally in the browser)");

  return {
    overview: overview, keywords: keywords, keyPoints: keyPoints,
    decisions: decisions, actionItems: actionItems, questions: questions,
    email: lines.join("\n"), wordCount: totalWords, duration: duration
  };
}

/* ---------------- Ask Your Meeting (grounded Q&A) ---------------- */
function answerQuestion(meeting, analysis, question){
  var q = String(question || "").trim();
  if (!q) return { answer: "Type a question about this meeting first.", quotes: [] };
  if (!meeting.segments.length) return { answer: "This meeting has no transcript yet, so there is no evidence to answer from.", quotes: [] };
  var items = sentenceItems(meeting);
  var qWords = contentWords(q);
  var quotes = [];
  function pushQuote(text, start, segIndex){
    if (quotes.some(function(x){ return x.text === text; })) return;
    quotes.push({ text: text, start: start, segIndex: segIndex });
  }

  var insufficient = {
    answer: "I can't answer that from this transcript — there isn't enough evidence in what was actually said. Try asking about the topics, decisions or action items that appear in the meeting.",
    quotes: []
  };

  /* decision intent */
  if (/\b(decid|decision|agree|agreed|conclusion|settled)\b/i.test(q)){
    var rel = analysis.decisions.filter(function(d){
      return !qWords.length || qWords.some(function(w){ return d.text.toLowerCase().indexOf(w) >= 0; });
    });
    var use = rel.length ? rel : analysis.decisions;
    if (!analysis.decisions.length) return { answer: "No decision was stated explicitly in this transcript, so I can't point to one.", quotes: [] };
    use.slice(0, 3).forEach(function(d){ pushQuote(d.text, d.start, d.segIndex); });
    return { answer: (rel.length ? "Here is what was decided on that:" : "Nothing was decided using those exact words, but these decisions were stated in the meeting:"), quotes: quotes };
  }
  /* who / owner intent */
  if (/\b(who|owner|responsible|assigned|in charge)\b/i.test(q)){
    var hits = analysis.actionItems.filter(function(a){
      return a.owner && qWords.some(function(w){ return a.task.toLowerCase().indexOf(w) >= 0; });
    });
    if (!hits.length) hits = analysis.actionItems.filter(function(a){ return a.owner; });
    if (!hits.length) return { answer: "No action items with a named owner were stated in this transcript — owners are only reported when someone is explicitly named.", quotes: [] };
    hits.slice(0, 4).forEach(function(a){ pushQuote(a.task + " — owner: " + a.owner + (a.due ? ", " + a.due : ""), a.start, a.segIndex); });
    return { answer: "Based on the action items stated in the meeting:", quotes: quotes };
  }
  /* when / due intent */
  if (/\b(when|deadline|due|date|schedule|timeline)\b/i.test(q)){
    var dated = analysis.actionItems.filter(function(a){ return a.due; });
    var dateItems = items.filter(function(it){ return DUE_RE.test(it.text) || /\b(january|february|march|april|may|june|july|august|september|october|november|december)\s+\d{1,2}\b/i.test(it.text); });
    dated.slice(0, 3).forEach(function(a){ pushQuote(a.task + " — " + a.due, a.start, a.segIndex); });
    dateItems.slice(0, 3).forEach(function(it){ pushQuote(it.text, it.start, it.segIndex); });
    if (!quotes.length) return { answer: "No dates or deadlines were stated explicitly in this transcript.", quotes: [] };
    return { answer: "These dates and deadlines were mentioned:", quotes: quotes };
  }
  /* general retrieval over sentences — with several question keywords,
     one stray word in common is not enough evidence */
  if (!qWords.length) return insufficient;
  var minMatched = qWords.length >= 3 ? 2 : 1;
  var scoredItems = items.map(function(item){
    var text = item.text.toLowerCase();
    var score = 0, matched = 0;
    qWords.forEach(function(w){ if (text.indexOf(w) >= 0){ score += 2; matched++; } });
    contentWords(item.text).forEach(function(w){ if (qWords.indexOf(w) >= 0) score += 0.5; });
    return { item: item, score: score, matched: matched };
  }).filter(function(x){ return x.matched >= minMatched && x.score >= 2; })
    .sort(function(a,b){ return b.score - a.score; });
  if (!scoredItems.length) return insufficient;
  scoredItems.slice(0, 3).forEach(function(x){ pushQuote(x.item.text, x.item.start, x.item.segIndex); });
  return {
    answer: "Here is the most relevant evidence from the transcript" +
      (speakerName(meeting, scoredItems[0].item.speakerId) ? " (closest match at " + fmtTime(scoredItems[0].item.start) + "):" : ":"),
    quotes: quotes
  };
}

/* ---------------- worker message handler (worker context only) ---------------- */
if (typeof WorkerGlobalScope !== "undefined" && self instanceof WorkerGlobalScope) {
  self.onmessage = function(ev) {
    var msg = ev.data || {};
    try {
      if (msg.type === "analyze") {
        self.postMessage({ id: msg.id, type: "analyzed", analysis: analyzeMeeting(msg.meeting) });
      } else if (msg.type === "parse") {
        self.postMessage({ id: msg.id, type: "parsed", parsed: parseTranscript(msg.text) });
      } else if (msg.type === "ask") {
        self.postMessage({ id: msg.id, type: "answered", result: answerQuestion(msg.meeting, msg.analysis, msg.question) });
      } else {
        self.postMessage({ id: msg.id, type: "error", message: "Unknown worker message: " + msg.type });
      }
    } catch (err) {
      self.postMessage({ id: msg.id, type: "error", message: String(err && err.message || err) });
    }
  };
}
