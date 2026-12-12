import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Presentation, PresentationFile } from "@oai/artifact-tool";

const WORKSPACE = process.cwd();
const BUILD_DIR = path.join(WORKSPACE, ".codex-presentation-build");
const FINAL_PPTX = path.join(WORKSPACE, "deliverables", "SmartTest-AI_Soutenance_2026-12-11_final.pptx");
const SKILL_DIR = "C:\\Users\\m\\.codex\\plugins\\cache\\openai-primary-runtime\\presentations\\26.1209.12334\\skills\\presentations";
const { finalizePresentation, resolvePresentationFont, makeSpeakerNotesParagraphs } =
  await import(pathToFileURL(path.join(SKILL_DIR, "container_tools", "artifact_tool_utils.mjs")).href);
const FONT = resolvePresentationFont({ availableFonts: ["Arial"] });
const C = {
  bg: "#0B1020", bg2: "#101A2C", panel: "#142139", panel2: "#192945",
  text: "#F4F6FB", muted: "#A5B3C9", faint: "#71819C", rule: "#2B3A54",
  analyst: "#35C7B2", generator: "#5B91FF", executor: "#F2A65A",
  critic: "#A88BFA", human: "#4FC58A", provider: "#45BED1",
  neutral: "#74829C", red: "#F16C70", white: "#FFFFFF",
};
const W = 1280, H = 720;

function box(slide, name, x, y, w, h, fill, stroke = "none", radius = 14) {
  return slide.shapes.add({
    name, geometry: "roundRect", position: { left:x, top:y, width:w, height:h },
    fill, line: { style:"solid", fill:stroke, width:stroke === "none" ? 0 : 1 },
    borderRadius: radius,
  });
}
function rect(slide, name, x, y, w, h, fill, stroke = "none") {
  return slide.shapes.add({
    name, geometry: "rect", position: { left:x, top:y, width:w, height:h },
    fill, line: { style:"solid", fill:stroke, width:stroke === "none" ? 0 : 1 },
  });
}
function ellipse(slide, name, x, y, w, h, fill, stroke = "none") {
  return slide.shapes.add({
    name, geometry: "ellipse", position: { left:x, top:y, width:w, height:h },
    fill, line: { style:"solid", fill:stroke, width:stroke === "none" ? 0 : 1 },
  });
}
function text(slide, name, value, x, y, w, h, size = "15pt", color = C.text, bold = false, align = "left") {
  const shape = slide.shapes.add({
    name, geometry: "textbox", position: { left:x, top:y, width:w, height:h },
    fill: "none", line: { style:"solid", fill:"none", width:0 },
  });
  shape.text = value;
  shape.text.style = {
    typeface: FONT, fontSize: size, color, bold, alignment: align,
    verticalAlignment: "middle", wrap: "square", autoFit: "shrinkText", insets: 0,
  };
  return shape;
}
function notes(slide, cues, sources) {
  slide.speakerNotes.text = makeSpeakerNotesParagraphs({ cues, sources });
}
function startSlide(title, subtitle, section, accent, index) {
  const slide = presentation.slides.add({ width:W, height:H });
  slide.background.fill = C.bg;
  rect(slide, "header-accent-"+index, 0, 0, W, 5, accent);
  text(slide, "slide-title-"+index, title, 62, 32, 1156, 48, "29pt", C.text, true);
  text(slide, "slide-subtitle-"+index, subtitle, 64, 84, 1136, 42, "14pt", C.muted, false);
  rect(slide, "subtitle-mark-"+index, 64, 135, 48, 3, accent);
  rect(slide, "footer-rule-"+index, 64, 675, 1152, 1, C.rule);
  text(slide, "footer-label-"+index, "SMARTTEST-AI  /  "+section.toUpperCase(), 64, 682, 850, 18, "9pt", C.faint, true);
  text(slide, "footer-number-"+index, String(index).padStart(2,"0")+"  /  25", 1120, 682, 96, 18, "9pt", C.faint, true, "right");
  return slide;
}
function panel(slide, x, y, w, h, title, body, accent, name) {
  box(slide, name, x, y, w, h, C.panel, C.rule, 12);
  rect(slide, name+"-accent", x, y+16, 4, h-32, accent);
  text(slide, name+"-title", title, x+20, y+14, w-38, 28, "15pt", accent, true);
  text(slide, name+"-body", body, x+20, y+51, w-38, h-64, "13pt", C.text, false);
}
function pill(slide, x, y, w, label, accent, name) {
  box(slide, name, x, y, w, 30, C.panel2, accent, 14);
  text(slide, name+"-label", label, x+8, y+1, w-16, 27, "10pt", accent, true, "center");
}
function arrow(slide, name, x, y, w, accent) {
  rect(slide, name+"-shaft", x, y+8, w-9, 3, accent);
  slide.shapes.add({
    name: name+"-head", geometry:"triangle",
    position:{left:x+w-14,top:y,width:14,height:19,rotation:90},
    fill:accent,line:{style:"solid",fill:"none",width:0},
  });
}
function node(slide, x, y, w, h, title, label, accent, name) {
  box(slide, name, x,y,w,h,C.panel,accent,12);
  ellipse(slide, name+"-dot", x+14,y+15,12,12,accent);
  text(slide, name+"-title", title, x+34,y+8,w-46,28,"14pt",C.text,true);
  if (h >= 72) text(slide, name+"-label", label, x+14,y+43,w-28,h-52,"11pt",C.muted,false);
}

const S = [
 {title:"SmartTest-AI", kind:"cover", sources:["README.md","experiments/reports/finalization-20261210.md"]},
 {title:"SmartTest-AI transforme un dépôt en preuves de test", section:"Synthèse", accent:C.provider, subtitle:"Un pipeline Python qui comprend le projet, cible des comportements et conserve chaque preuve"},
 {title:"La couverture ne suffit pas à juger un test", section:"Problème", accent:C.analyst, subtitle:"Un bon résultat combine exécution fiable, pertinence fonctionnelle et capacité à révéler des défauts"},
 {title:"Une couleur par responsabilité", section:"Architecture", accent:C.neutral, subtitle:"Le même code couleur suit les agents, l'exécution et la validation dans tout le diaporama"},
 {title:"Architecture de bout en bout", section:"Architecture", accent:C.neutral, subtitle:"Les preuves remontent de Docker vers le graphe, le Critique et la revue humaine"},
 {title:"Project Intelligence prépare le contexte partagé", section:"Compréhension", accent:C.provider, subtitle:"L'inspection croise le dépôt avant de décider comment le tester"},
 {title:"L'environnement est préparé avant la baseline", section:"Préparation", accent:C.executor, subtitle:"Les dépendances et la configuration de test sont isolées du projet et des secrets réels"},
 {title:"L'Analyste transforme les preuves en scénarios", section:"Agents", accent:C.analyst, subtitle:"Chaque cible doit relier une lacune mesurée à un comportement attendu et à sa source"},
 {title:"Le Générateur produit ou répare une suite ciblée", section:"Agents", accent:C.generator, subtitle:"Le contexte utile comprend contrats, fixtures, dépendances et échecs précis"},
 {title:"L'Exécuteur produit les preuves techniques", section:"Agents", accent:C.executor, subtitle:"Pytest, couverture et mutations s'exécutent dans le runner Docker contraint"},
 {title:"Le Critique sépare technique et pertinence", section:"Agents", accent:C.critic, subtitle:"Le score calculé et le verdict s'appuient sur les dimensions sémantiques et les preuves Python"},
 {title:"LangGraph boucle seulement si une cible existe", section:"Orchestration", accent:C.neutral, subtitle:"Le meilleur candidat exécuté est conservé; l'infrastructure ne déclenche pas une réparation aveugle"},
 {title:"Human-in-the-Loop garde la décision finale", section:"Validation humaine", accent:C.human, subtitle:"L'utilisateur édite, relance, revalide, accepte ou refuse avant toute application"},
 {title:"Desktop réunit configuration, workflow et preuves", section:"Desktop", accent:C.human, subtitle:"Vues schématiques de l'application actuelle; les vues Review et Benchmarks sont reconstruites, pas des captures archivées"},
 {title:"Tool-First limite les appels LLM redondants", section:"LLM", accent:C.provider, subtitle:"Les outils déterministes passent d'abord; chaque agent garde son profil et son fournisseur configurables"},
 {title:"Trois benchmarks, trois rôles d'évaluation", section:"Benchmarks", accent:C.provider, subtitle:"HumanEval et MBPP évaluent notre protocole adapté de tests; SWE-bench garde son évaluation officielle distincte"},
 {title:"Les métriques doivent garder leurs dénominateurs", section:"Méthode", accent:C.neutral, subtitle:"Couverture lignes, branches, suites et mutations ne sont pas interchangeables"},
 {title:"MBPP montre un gain sur deux instances et une limite sur une", section:"Résultats", accent:C.provider, subtitle:"Pilote Groq du 10 décembre 2026; verdict commun disponible seulement pour certaines stratégies"},
 {title:"HumanEval confirme des résultats mixtes", section:"Résultats", accent:C.provider, subtitle:"Pilotes du 10 décembre; le statut du candidat peut différer de celui du workflow"},
 {title:"HumanEval/127 a réparé un échec sans relancer tout le cycle", section:"Étude de cas", accent:C.generator, subtitle:"Une exécution réelle a progressé de 4/5 à 5/5 tests; les résultats restent propres à cette instance"},
 {title:"Un dépôt inconnu révèle les limites du diagnostic", section:"Généralisation", accent:C.executor, subtitle:"Hexagonal Architecture a montré pourquoi échec d'un test et panne d'environnement doivent être séparés"},
 {title:"Une trace d'exécution relie appels, preuves et verdicts", section:"Observabilité", accent:C.provider, subtitle:"Les événements d'agents, les événements techniques et les artefacts HITL gardent leur chronologie"},
 {title:"Les protections séparent le dépôt, le runner et l'utilisateur", section:"Sécurité", accent:C.human, subtitle:"Les agents n'écrivent pas dans le code source évalué; l'utilisateur conserve le contrôle de son projet"},
 {title:"Le pilote prouve des cas, pas encore la généralisation", section:"Limites", accent:C.red, subtitle:"La prochaine étape est un protocole répété sur un corpus plus large et une infrastructure Docker stable"},
 {title:"Conclusion et démonstration", section:"Soutenance", accent:C.provider, subtitle:"SmartTest-AI relie compréhension, tests ciblés, validation reproductible et décision humaine"},
];

const presentation = Presentation.create({ slideSize:{ width:W, height:H } });

function drawCover(index) {
  const slide = presentation.slides.add({ width:W, height:H });
  slide.background.fill = C.bg;
  ellipse(slide,"cover-glow-1",690,0,590,590,"#12203D");
  ellipse(slide,"cover-glow-2",930,350,350,350,"#1A2750");
  text(slide,"cover-kicker","SOUTENANCE  /  IA",76,78,650,28,"12pt",C.provider,true);
  text(slide,"cover-title","SmartTest-AI",76,154,640,82,"48pt",C.text,true);
  text(slide,"cover-subtitle","Génération et validation autonome de tests unitaires et d’intégration",78,249,620,94,"25pt","#D0D9EA",false);
  text(slide,"cover-purpose","Comprendre le projet  →  cibler un comportement  →  produire une preuve",80,370,630,58,"16pt",C.muted,false);
  const colors=[C.analyst,C.generator,C.executor,C.critic];
  const titles=["Analyste","Générateur","Exécuteur","Critique"];
  const glyphs=["A","G","▶","C"];
  for(let i=0;i<4;i++){
    const x=774+i*111;
    box(slide,"cover-agent-"+i,x,276,88,104,C.panel,colors[i],16);
    ellipse(slide,"cover-orbit-"+i,x+25,286,38,38,C.bg,colors[i]);
    text(slide,"cover-glyph-"+i,glyphs[i],x+27,289,34,31,"16pt",colors[i],true,"center");
    text(slide,"cover-agent-name-"+i,titles[i],x+7,336,74,25,"10pt",C.text,true,"center");
    if(i<3) arrow(slide,"cover-link-"+i,x+88,320,23,colors[i]);
  }
  text(slide,"cover-meta","SmartTest-AI  ·  11 décembre 2026",78,606,620,24,"12pt",C.faint,false);
  text(slide,"cover-legend","TEAL Analyste   BLEU Générateur   ORANGE Docker/Pytest   VIOLET Critique   VERT HITL",78,653,1120,21,"10pt",C.muted,false);
  notes(slide,["Présenter le projet comme un système de génération et d'évaluation de tests, pas comme un générateur de code général.","Le code couleur reste constant d'une diapositive à l'autre."],["README.md — description du moteur et des entrées prises en charge.","experiments/reports/finalization-20261210.md — bilan des résultats archivés."]);
}

function drawContentSlide(d, index) {
 const slide = startSlide(d.title,d.subtitle,d.section,d.accent,index);
 const y0=164;
 if(index===2){
   const cards=[
    ["ENTRÉE","Projet Python","Dossier local, ZIP ou dépôt Git",C.provider],
    ["AGENTS","4 rôles","Analyste → Générateur → Exécuteur → Critique",C.analyst],
    ["PREUVES","Runner isolé","Pytest, couverture, mutations, logs",C.executor],
    ["CONTRÔLE","Revue humaine","Modifier, revalider, accepter ou refuser",C.human],
   ];
   cards.forEach((a,i)=>{const x=66+i*286;box(slide,"summary-card-"+i,x,184,262,212,C.panel,a[3],15);pill(slide,x+17,201,114,a[0],a[3],"summary-pill-"+i);text(slide,"summary-head-"+i,a[1],x+17,250,226,34,"17pt",C.text,true);text(slide,"summary-copy-"+i,a[2],x+17,296,226,72,"13pt",C.muted);});
   box(slide,"summary-bottom",66,440,1140,109,C.panel2,C.provider,14);
   text(slide,"summary-bottom-title","Question du projet",88,457,245,27,"15pt",C.provider,true);
   text(slide,"summary-bottom-copy","Comment produire des tests ciblés et crédibles sur un projet inconnu, puis prouver leur comportement sans confondre couverture, réussite et pertinence ?",330,454,840,62,"15pt",C.text);
   text(slide,"summary-thesis","La valeur se mesure aux preuves et aux décisions traçables, pas au volume de tests générés",88,577,1085,32,"14pt",C.human,true);
   notes(slide,["Présenter le problème central et la réponse système en moins d'une minute.","Le pipeline vise les projets Python; d'autres langages peuvent être détectés mais n'ont pas d'adaptateur d'exécution."],["README.md — périmètre du support et workflow Python.","experiments/reports/finalization-20261210.md — synthèse."]);
 } else if(index===3){
   const cards=[
    ["01","Couverture","Le code est exécuté; cela ne prouve pas la force des assertions",C.analyst],
    ["02","Exécution","Les tests doivent collecter et réussir dans l'environnement préparé",C.executor],
    ["03","Pertinence","Les assertions doivent refléter un contrat visible et défendable",C.critic],
    ["04","Détection","Les mutations montrent si les tests réagissent à certaines fautes",C.generator],
   ];
   cards.forEach((a,i)=>{const x=64+i*286;box(slide,"limits-"+i,x,y0,264,206,C.panel,C.rule,14);text(slide,"limits-num-"+i,a[0],x+18,y0+17,50,28,"14pt",a[3],true);text(slide,"limits-head-"+i,a[1],x+18,y0+56,226,30,"18pt",C.text,true);text(slide,"limits-copy-"+i,a[2],x+18,y0+101,226,82,"13pt",C.muted);});
   box(slide,"coverage-warning",64,399,1152,117,"#261D2A",C.red,14);
   text(slide,"coverage-warning-title","Lecture correcte d'un résultat",88,416,320,25,"15pt",C.red,true);
   text(slide,"coverage-warning-copy","100 % de lignes ou de branches peut coexister avec un mauvais oracle, une assertion fragile ou un test qui échoue. La pertinence reste une évaluation distincte.",88,451,1080,52,"16pt",C.text);
   text(slide,"coverage-warning-note","Décision d'acceptation = contraintes techniques + qualité sémantique, jamais la couverture seule",88,537,1080,32,"13pt",C.muted,true);
   notes(slide,["Insister sur la différence entre activité du code et force d'un test.","Donner l'exemple du run MBPP/117 où le direct atteint la couverture complète, mais une assertion échoue."],["README.md — section Métriques.","experiments/reports/mbpp-groq-desktop-audit-20261210.md — MBPP/117."]);
 } else if(index===4){
   const legend=[
    [C.analyst,"ANALYSTE","Analyse structurelle et plan comportemental"],
    [C.generator,"GÉNÉRATEUR","Tests, réparation ciblée et préservation"],
    [C.executor,"EXÉCUTEUR","Docker, Pytest, couverture, mutation"],
    [C.critic,"CRITIQUE","Pertinence, preuves et verdict"],
    [C.human,"HUMAIN","Édition, décision et application"],
    [C.provider,"LLM / OUTILS","Fournisseur distant ou local et outils déterministes"],
   ];
   legend.forEach((a,i)=>{const col=i%2,row=Math.floor(i/2),x=80+col*558,y=166+row*132;box(slide,"legend-card-"+i,x,y,520,102,C.panel,C.rule,14);ellipse(slide,"legend-dot-"+i,x+18,y+28,42,42,a[0]);text(slide,"legend-name-"+i,a[1],x+78,y+18,205,26,"13pt",a[0],true);text(slide,"legend-desc-"+i,a[2],x+78,y+48,410,40,"12pt",C.muted);});
   notes(slide,["Utiliser cette légende comme repère visuel pendant toute la soutenance."],["Architecture des agents dans agents/generic_pipeline.py et graph/generic_workflow.py.","Interface et validation humaine dans desktop/src/App.tsx."]);
 } else if(index===5){
   node(slide,70,224,194,116,"Entrée projet","Local · ZIP · dépôt Git",C.provider,"arch-input");
   arrow(slide,"arch-a1",264,275,42,C.provider);
   node(slide,306,224,190,116,"Project Intelligence","AST · manifests · docs",C.provider,"arch-intel");
   arrow(slide,"arch-a2",496,275,40,C.neutral);
   box(slide,"arch-graph",538,160,364,360,C.bg2,C.neutral,18);
   text(slide,"arch-graph-title","LangGraph · état partagé",560,174,318,33,"17pt",C.text,true);
   const arr=[[C.analyst,"Analyste"],[C.generator,"Générateur"],[C.executor,"Exécuteur"],[C.critic,"Critique"]];
   arr.forEach((a,i)=>node(slide,562,224+i*68,312,56,a[1],"Plan / tests / preuves / décision",a[0],"arch-agent-"+i));
   arrow(slide,"arch-a3",902,275,40,C.executor);
   node(slide,942,224,270,116,"Runner Docker","Pytest · couverture · mutations",C.executor,"arch-runner");
   box(slide,"arch-hitl",656,552,300,74,C.panel,C.human,16);
   text(slide,"arch-hitl-label","Diff Review  →  Revalider  →  Apply",674,570,264,33,"14pt",C.human,true,"center");
   rect(slide,"arch-loop-line",704,520,3,32,C.critic);
   text(slide,"arch-loop-label","candidat et artefacts persistés",70,553,440,46,"12pt",C.muted,false);
   notes(slide,["Décrire les flux principaux et les retours de preuve vers le graphe.","La vue résume les composants existants; les quatre agents gardent leurs rôles distincts."],["graph/generic_workflow.py — nœuds, transitions et routage conditionnel.","graph/state.py — état partagé.","adapters/python.py et sandbox/generic_runner.py — exécution Python isolée."]);
 } else if(index===6){
   panel(slide,66,166,354,204,"Sources du dépôt","README et documentation\npyproject, requirements, lockfiles\nDockerfile, CI, Makefile, scripts\ncode source, tests, conftest\n.env.example et classes Settings",C.provider,"intel-sources");
   panel(slide,462,166,354,204,"Faits extraits","Modules, signatures et imports\nDépendances déclarées et détectées\nFixtures, marqueurs et plugins\nVariables et contraintes de configuration\nBranches et tests déjà présents",C.analyst,"intel-facts");
   panel(slide,858,166,354,204,"Contexte partagé","Architecture et responsabilités\nContrats prouvés vs hypothèses\nBesoins runtime vs besoins de test\nPré-requis de l'environnement\nPreuves conservées pour les agents",C.generator,"intel-context");
   box(slide,"intel-principle",66,407,1146,102,C.panel2,C.provider,14);
   text(slide,"intel-principle-title","Décision avant inventaire",89,422,380,27,"15pt",C.provider,true);
   text(slide,"intel-principle-body","Le système croise les sources puis vérifie les hypothèses avec AST, imports, configurations et diagnostics. Une documentation trouvée n'est jamais exécutée aveuglément.",89,456,1085,39,"14pt",C.text);
   notes(slide,["Project Intelligence sert de contexte réutilisé par l'Analyste, le Générateur et le Critique.","Les valeurs de secrets ne sont pas affichées dans les traces."],["tools/project_intelligence.py.","adapters/python.py.","agents/generic_pipeline.py — construction du contexte agentique."]);
 } else if(index===7){
   const steps=[
    ["1","Inspecter","Arborescence, manifests, versions Python et configurations",C.provider],
    ["2","Résoudre","Dépendances Python et système depuis les preuves disponibles",C.analyst],
    ["3","Préparer","Image adaptée, variables de test isolées, fichiers temporaires courts",C.executor],
    ["4","Mesurer","Baseline Pytest et couverture avant génération",C.executor],
   ];
   steps.forEach((a,i)=>{const y=168+i*104;ellipse(slide,"env-step-"+i,84,y+11,44,44,a[3]);text(slide,"env-num-"+i,a[0],84,y+12,44,42,"16pt",C.bg,true,"center");text(slide,"env-head-"+i,a[1],150,y,205,27,"16pt",a[3],true);text(slide,"env-copy-"+i,a[2],150,y+34,940,38,"14pt",C.text);if(i<3)rect(slide,"env-stem-"+i,104,y+55,2,49,C.rule);});
   box(slide,"env-gate",980,190,214,221,"#211F29",C.executor,16);
   text(slide,"env-gate-title","Pré-baseline",1000,211,176,28,"15pt",C.executor,true,"center");
   text(slide,"env-gate-copy","Collecte bloquée ?\nClasser la cause\nDépendance\nConfiguration\nCode / tests\nInfrastructure",1004,251,168,138,"13pt",C.text,false,"center");
   text(slide,"env-caveat","Les configurations de test sont séparées des secrets et services de production; un prérequis ambigu devient un blocage explicite.",86,590,1085,42,"14pt",C.muted);
   notes(slide,["Expliquer que baseline et candidats doivent partager la même configuration de test.","Les copies temporaires courtes préservent les fichiers du projet; la cause d'un EIO doit être vérifiée, pas supposée."],["tools/project_intelligence.py — manifests, environnement et fixtures.","sandbox/dependency_image.py — résolution/build d'image.","sandbox/generic_runner.py — staging et cycle Docker."]);
 } else if(index===8){
   panel(slide,70,176,320,228,"Entrées","Project Intelligence\nAST et signatures\nTests et fixtures existants\nCouverture et branches manquantes\nProblem Ledger",C.analyst,"analyst-input");
   arrow(slide,"analyst-arrow",390,276,72,C.analyst);
   box(slide,"analyst-plan",470,176,740,228,C.panel,C.analyst,16);
   text(slide,"analyst-plan-title","Plan comportemental",496,196,690,31,"18pt",C.analyst,true);
   const fields=[["Comportement","que doit observer le test"],["Preuve source","fichier, fonction ou branche"],["Oracle","résultat établi par contrat"],["Priorité","risque et lacune mesurée"],["Type","unitaire ou intégration selon l'interaction"]];
   fields.forEach((a,i)=>{const y=240+i*31;text(slide,"analyst-key-"+i,a[0],500,y,178,24,"12pt",C.text,true);text(slide,"analyst-value-"+i,a[1],694,y,475,24,"12pt",C.muted);});
   box(slide,"analyst-tool-first",70,445,1140,110,C.panel2,C.provider,14);
   text(slide,"analyst-tool-title","Tool-First",92,462,160,27,"15pt",C.provider,true);
   text(slide,"analyst-tool-copy","AST et couverture proposent les faits prouvés. Le LLM intervient pour interpréter un contrat, prioriser les scénarios ou lever une ambiguïté; un plan sans cible actionnable n'entraîne pas de génération.",252,457,920,62,"14pt",C.text);
   notes(slide,["Un scénario utile est traçable à une preuve et à un résultat attendu.","La couverture mise à jour sert au cycle suivant pour éviter de redemander une branche déjà couverte sans raison."],["agents/generic_pipeline.py — analyze_node et plan_node.","tools/prompt_templates.py — contrat Analyste."]);
 } else if(index===9){
   const modes=[
    ["GÉNÉRATION INITIALE","Écrire des tests à partir des scénarios retenus",C.generator],
    ["RÉPARATION CIBLÉE","Réparer les tests identifiés par Pytest ou le Critique",C.red],
    ["COMPLÉMENT MESURÉ","Ajouter un cas si une lacune vérifiable subsiste",C.analyst],
   ];
   modes.forEach((a,i)=>panel(slide,70+i*386,176,356,175,a[0],a[1],a[2],"gen-mode-"+i));
   box(slide,"gen-validation",70,391,1140,156,C.panel,C.generator,16);
   text(slide,"gen-validation-title","Avant l'exécuteur",92,408,250,28,"16pt",C.generator,true);
   const checks=["Syntaxe et fonctions de test","Imports et dépendances disponibles","Fixtures et signatures du projet","Doublons et tests déjà passants","Scénarios reportés ou bloqués justifiés"];
   checks.forEach((a,i)=>{const x=94+(i%3)*350,y=454+Math.floor(i/3)*38;ellipse(slide,"gen-check-dot-"+i,x,y+4,14,14,C.generator);text(slide,"gen-check-"+i,a,x+24,y-1,305,28,"12pt",C.text);});
   text(slide,"gen-preserve","Règle de conservation : garder les tests validés et le meilleur candidat exécuté",86,575,1080,36,"14pt",C.human,true);
   notes(slide,["La stratégie Direct LLM reste un seul appel; la boucle de réparation appartient à la stratégie multi-agent.","Le Générateur ne doit pas inventer une dépendance absente ni une assertion sans oracle."],["agents/generic_pipeline.py — generate_node et validation du candidat.","tools/prompt_templates.py — prompt de génération.","experiments/reports/mbpp-groq-desktop-audit-20261210.md — analyse des générations directes et multi-agents."]);
 } else if(index===10){
   const stages=[
    ["Collecte","Pytest détecte les cas et fixtures",C.executor],
    ["Exécution","réussite, échec ou erreur de setup",C.executor],
    ["Couverture","lignes, branches, ratio combiné",C.analyst],
    ["Mutations","mutants tués et survivants",C.critic],
   ];
   stages.forEach((a,i)=>{const x=70+i*286;node(slide,x,197,250,130,a[0],a[1],a[2],"exec-stage-"+i);if(i<3)arrow(slide,"exec-link-"+i,x+250,252,36,a[2]);});
   box(slide,"exec-docker",70,374,1126,133,C.panel2,C.executor,15);
   text(slide,"exec-docker-title","Runner Docker",94,392,250,28,"16pt",C.executor,true);
   text(slide,"exec-docker-copy","Conteneur contraint et sans réseau pour les tests · utilisateur non privilégié · répertoire temporaire court avant montage · artefacts autorisés récupérés avant arrêt du conteneur",94,432,1070,54,"14pt",C.text);
   pill(slide,86,542,147,"JUnit XML",C.executor,"exec-pill-junit");
   pill(slide,246,542,177,"coverage.json",C.executor,"exec-pill-coverage");
   pill(slide,436,542,168,"logs Pytest",C.executor,"exec-pill-logs");
   pill(slide,617,542,186,"résultats mutants",C.critic,"exec-pill-mut");
   pill(slide,816,542,176,"preuves holdout",C.provider,"exec-pill-holdout");
   text(slide,"exec-classify","Collecte, setup, dépendance et infrastructure sont des phases distinctes d'un échec d'assertion",86,597,1100,34,"13pt",C.muted);
   notes(slide,["Faire comprendre l'ordre du cycle du conteneur : démarrer, préparer le tmpfs, copier, exécuter, récupérer les résultats, nettoyer.","Le statut d'infrastructure ne doit pas être converti en défaut des tests."],["sandbox/generic_runner.py — staging Docker, Pytest, résultats JUnit et couverture.","experiments/generic_mutation.py — évaluation mutation."]);
 } else if(index===11){
   const dims=[
    ["Validité technique","collecte, imports, pytest, stabilité",C.executor],
    ["Pertinence sémantique","contrat, oracle, diversité et ancrage",C.critic],
    ["Couverture ciblée","lignes et branches nouvellement exercées",C.analyst],
    ["Force des assertions","mutants tués, erreurs et cas limites",C.generator],
   ];
   dims.forEach((a,i)=>{const col=i%2,row=Math.floor(i/2),x=70+col*570,y=172+row*151;panel(slide,x,y,536,122,a[0],a[1],a[2],"critic-dim-"+i);});
   box(slide,"critic-formula",70,497,1140,93,C.panel2,C.critic,14);
   text(slide,"critic-formula-title","Contrat de score",91,510,200,25,"14pt",C.critic,true);
   text(slide,"critic-formula-copy","Le LLM retourne dimensions, justifications et constats structurés; Python valide les preuves et calcule le score. Le verdict sépare statut du workflow, qualité du candidat, interne et évaluateur commun.",292,510,886,53,"13pt",C.text);
   text(slide,"critic-gate","Sans preuve suffisante : incertain, jamais accepté par défaut",90,610,1080,28,"13pt",C.red,true);
   notes(slide,["Un score technique élevé ne remplace pas la pertinence; les seuils ne sont pas abaissés.","Le Critique ne doit pas inventer un comportement attendu."],["agents/generic_pipeline.py — critic_node et score Python.","tools/critic_schema.py — schéma et validation des réponses.","experiments/reports/finalization-20261210.md — distinction des scores et verdicts."]);
 } else if(index===12){
   const xs=[60,292,524,756,988];
   const ns=[
    ["Analyse","facts projet",C.provider],
    ["Analyste","scénarios ciblés",C.analyst],
    ["Générateur","suite / réparation",C.generator],
    ["Exécuteur","preuves Pytest",C.executor],
    ["Critique","verdict + cibles",C.critic],
   ];
   ns.forEach((a,i)=>{node(slide,xs[i],218,194,112,a[0],a[1],a[2],"graph-node-"+i);if(i<4)arrow(slide,"graph-flow-"+i,xs[i]+194,263,34,a[2]);});
   box(slide,"graph-loop",296,384,652,123,C.panel2,C.critic,16);
   text(slide,"graph-loop-title","Boucle bornée",318,401,220,27,"16pt",C.critic,true);
   text(slide,"graph-loop-copy","Nouvelle itération uniquement si un échec attribué, une cible du Critique, une branche manquante ou un mutant survivant donne un objectif mesurable.",318,438,600,49,"13pt",C.text);
   rect(slide,"graph-loop-v",837,330,3,54,C.critic);
   rect(slide,"graph-loop-h",532,381,308,3,C.critic);
   const stops=[["Cible vide","stagnation / fin",C.neutral],["Panne infra","arrêt sans LLM",C.red],["Candidat meilleur","préservé",C.human]];
   stops.forEach((a,i)=>pill(slide,70+i*378,545,340,a[0]+"  ·  "+a[1],a[2],"graph-stop-"+i));
   notes(slide,["Le routeur distingue panne technique et défaut attribuable au test.","Le meilleur candidat reste disponible même si une génération ultérieure échoue."],["graph/generic_workflow.py — conditions et routes LangGraph.","graph/state.py — état partagé et budgets.","agents/generic_pipeline.py — stagnation, repair targets et candidat conservé."]);
 } else if(index===13){
   const stages=[
    ["1","Inspecter","Code AI Generated v0 et origine",C.generator],
    ["2","Éditer","Monaco conserve original et version humaine",C.human],
    ["3","Run Test","Exécuter la version modifiée sans appel LLM",C.executor],
    ["4","Revalider","Dernière révision + fingerprint courant",C.critic],
    ["5","Décider","Accept / Reject / Apply par candidat exact",C.human],
   ];
   stages.forEach((a,i)=>{const x=56+i*242;box(slide,"hitl-step-"+i,x,201,218,182,C.panel,a[3],14);ellipse(slide,"hitl-num-bg-"+i,x+15,216,42,42,a[3]);text(slide,"hitl-num-"+i,a[0],x+15,216,42,42,"15pt",C.bg,true,"center");text(slide,"hitl-title-"+i,a[1],x+18,276,181,29,"15pt",a[3],true);text(slide,"hitl-copy-"+i,a[2],x+18,316,181,53,"12pt",C.text);if(i<4)arrow(slide,"hitl-arrow-"+i,x+218,282,24,a[3]);});
   box(slide,"hitl-invalidation",72,428,1128,113,C.panel2,C.human,15);
   text(slide,"hitl-invalidation-title","Toute modification invalide les anciennes preuves",96,447,560,26,"16pt",C.human,true);
   text(slide,"hitl-invalidation-copy","Historique, révisions, exécutions et destinations restent traçables. La validation groupée porte sur le candidat exact avant Apply; les actions répétées et doublons sont empêchés.",96,485,1065,39,"14pt",C.text);
   notes(slide,["Décrire le Human-in-the-Loop comme un contrôle réel, pas un bouton d'acceptation cosmétique.","L'utilisateur peut éditer le dépôt local ou cloné; les agents n'écrivent pas automatiquement dans le code évalué."],["desktop/src/App.tsx — Diff Review, versions et actions.","desktop/backend/app/core.py — modification, exécution, validation et application HITL.","desktop/backend/tests/test_desktop_backend.py et desktop/src/App.test.tsx — parcours de validation."]);
 } else if(index===14){
   // Five editable wireframe panels are explicitly identified as diagrams, not screenshots.
   const cards=[
    ["OVERVIEW","Choisir le projet et lancer",C.provider],
    ["AI WORKFLOW","Voir les quatre agents et le routage réel",C.analyst],
    ["TEST REVIEW","Éditer, exécuter, revalider, accepter",C.human],
    ["BENCHMARK LAB","Sélectionner une instance et lire les artefacts",C.critic],
   ];
   cards.forEach((a,i)=>{const col=i%2,row=Math.floor(i/2),x=66+col*572,y=166+row*196;box(slide,"screen-"+i,x,y,538,174,C.bg2,C.rule,16);box(slide,"screen-top-"+i,x+12,y+12,514,28,C.panel,C.rule,8);ellipse(slide,"screen-light-"+i,x+22,y+22,7,7,a[2]);text(slide,"screen-section-"+i,a[0],x+39,y+14,260,24,"9pt",a[2],true);rect(slide,"screen-sidebar-"+i,x+14,y+49,78,106,C.panel,C.rule);for(let j=0;j<5;j++)rect(slide,"screen-nav-"+i+"-"+j,x+25,y+59+j*17,54,4,j===i? a[2]:C.rule);text(slide,"screen-window-title-"+i,a[1],x+110,y+54,390,28,"13pt",C.text,true);for(let j=0;j<3;j++)box(slide,"screen-card-"+i+"-"+j,x+110+j*130,y+93,116,53,C.panel,C.rule,7);});
   text(slide,"screen-disclosure","Schémas de lecture reconstruits à partir des vues et composants Desktop; aucune capture de run n'est présentée comme réelle.",78,565,1100,48,"13pt",C.muted);
   notes(slide,["Préciser que ces vues schématiques montrent les surfaces du produit, pas des screenshots réels.","L'interface réelle a été ouverte sans backend; seuls l'accueil et la navigation étaient visibles, sans historique chargé."],["desktop/src/App.tsx — navigation, accueil et workflow.","desktop/src/components/AIWorkflowView.tsx.","desktop/src/components/BenchmarksView.tsx.","desktop/src/liquid.css — identité visuelle."]);
 } else if(index===15){
   const roles=[
    ["Analyste","AST, signatures, couverture",C.analyst,"LLM si ambiguïté sémantique"],
    ["Générateur","Plan, fixtures, erreurs ciblées",C.generator,"LLM pour écrire / réparer"],
    ["Critique","Pytest, contrats, assertions, mutations",C.critic,"LLM pour pertinence sémantique"],
   ];
   roles.forEach((a,i)=>{const x=70+i*385;box(slide,"tool-role-"+i,x,174,354,212,C.panel,a[2],14);pill(slide,x+18,192,104,a[0],a[2],"tool-role-pill-"+i);text(slide,"tool-role-evidence-"+i,a[1],x+20,242,310,46,"14pt",C.text,true);rect(slide,"tool-sep-"+i,x+20,301,310,1,C.rule);text(slide,"tool-role-llm-"+i,a[3],x+20,317,310,44,"12pt",C.muted);});
   box(slide,"tool-settings",70,418,1140,134,C.panel2,C.provider,15);
   text(slide,"tool-settings-title","Profils et fournisseur",92,435,300,26,"16pt",C.provider,true);
   text(slide,"tool-settings-copy","Ollama ou API compatible OpenAI · modèle et budget indépendants par rôle · contexte, tokens, délai et prompt configurables · clé distante conservée dans le coffre système",92,476,1087,52,"14pt",C.text);
   text(slide,"tool-telemetry","Télémétrie séparée : appels logiques · tentatives fournisseur · retries quota/réseau · réparations agentiques · tokens · attente et durée active",92,577,1086,47,"13pt",C.muted);
   notes(slide,["Tool-First ne veut pas dire sans LLM; il évite l'appel lorsqu'une preuve déterministe répond déjà à la question.","Les limites partagées du fournisseur respectent RPM/TPM et Retry-After, avec annulation bornée."],["tools/llm_provider.py et tools/llm_usage.py.","desktop/backend/app/core.py — Settings et profils.","experiments/reports/humaneval-groq-desktop-audit-20261210.md — causes de quota et correctifs."]);
 } else if(index===16){
   const cols=[
    ["HumanEval","Fonctions Python courtes\nNotre protocole : suite visible partielle + tests réservés\nMesure adaptée de test, pas pass@k",C.provider],
    ["MBPP","Problèmes Python de programmation\nSuite officielle ou partition visible/holdout\nRéférence, Direct, Multi-agent comparés",C.analyst],
    ["SWE-bench Lite","Tickets d'ingénierie réels\nTests de régression sur commit défectueux puis corrigé\nPatch de référence caché aux agents",C.executor],
   ];
   cols.forEach((a,i)=>panel(slide,70+i*383,176,354,225,a[0],a[1],a[2],"bench-card-"+i));
   box(slide,"bench-common",70,444,1140,113,C.panel2,C.provider,15);
   text(slide,"bench-common-title","Trois stratégies sur les mêmes instances",92,461,430,25,"16pt",C.provider,true);
   text(slide,"bench-common-copy","Reference (tests existants)  →  Direct LLM (une génération)  →  Multi-agent (LangGraph et réparations bornées)  →  évaluateur commun et preuves conservées",92,500,1078,38,"14pt",C.text);
   notes(slide,["Distinguer les scores officiels des mesures adaptées à la génération de tests.","SWE-bench officiel mesure la résolution de tickets par patch; le projet l'utilise aussi pour un protocole séparé de test de régression."],["README.md — protocoles HumanEval, MBPP, SWE-bench.","experiments/benchmark_pipeline.py.","experiments/swebench.py — adaptateur et split officiel."]);
 } else if(index===17){
   const defs=[
    ["Couverture lignes","Statements exécutés / statements mesurés",C.analyst],
    ["Couverture branches","Arcs mesurés / arcs exécutés",C.analyst],
    ["Ratio combiné","Percent_covered de Coverage.py, à part",C.neutral],
    ["Mutation globale","Mutants tués / mutants créés",C.critic],
    ["Mutation incrémentale","Mutants supplémentaires tués / survivants de référence",C.generator],
    ["Holdout","Tests réservés à l'évaluateur, jamais dans le prompt",C.provider],
   ];
   defs.forEach((a,i)=>{const col=i%2,row=Math.floor(i/2),x=70+col*571,y=163+row*126;box(slide,"metric-"+i,x,y,535,105,C.panel,C.rule,13);rect(slide,"metric-accent-"+i,x,y,4,105,a[2]);text(slide,"metric-title-"+i,a[0],x+18,y+14,485,26,"14pt",a[2],true);text(slide,"metric-def-"+i,a[1],x+18,y+50,485,39,"12pt",C.text);});
   box(slide,"metric-rule",70,550,1140,65,"#231D29",C.red,12);
   text(slide,"metric-rule-text","Une valeur absente ou non comparable reste n/a; erreur d'infrastructure ≠ zéro qualité",89,566,1095,33,"14pt",C.red,true);
   notes(slide,["Montrer que les métriques doivent garder leur définition et leur dénominateur.","Un holdout MBPP/HumanEval est public et adapté; il n'offre pas la garantie d'un oracle privé."],["experiments/reports/finalization-20261210.md — version de métriques 2.0.","experiments/reports/mbpp-groq-desktop-audit-20261210.md — couverture, mutation et holdout."]);
 } else if(index===18){
   // MBPP comparison: values kept on a common evaluator only where actually available.
   const x0=70,y0=169,widths=[150,278,278,360];
   const headers=["Instance","Reference","Direct","Multi-agent"];
   let xp=x0;
   headers.forEach((h,i)=>{rect(slide,"mbpp-head-"+i,xp,y0,widths[i],42,C.panel2);text(slide,"mbpp-head-txt-"+i,h,xp+9,y0+6,widths[i]-18,30,"12pt",i===3?C.generator:C.text,true);xp+=widths[i];});
   const rows=[
    ["MBPP/16","PASS\n83,3 % lignes · 50 % branches","PASS · 5/5\nCommun 98 (100 tech / 92 sém.)","ACCEPTED · 2/2\nCommun 93 (100 tech / 72 sém.)"],
    ["MBPP/453","PASS\n90 % lignes · 80 % branches","ERROR\nGénération syntaxiquement invalide","UNCERTAIN · 2/2\nInterne 69 sém.; commun indisponible"],
    ["MBPP/117","PASS\n90 % lignes · 83,3 % branches","FAILED · 5/6\nCommun 59,5; rejet après échec pytest","ACCEPTED interne · 4/4\nSém. interne 81; commun incertain"],
   ];
   rows.forEach((row,r)=>{let x=x0,y=y0+42+r*102;row.forEach((val,i)=>{const fill=r%2===0?C.bg2:C.bg;rect(slide,"mbpp-cell-"+r+"-"+i,x,y,widths[i],102,fill,C.rule);const color=i===3?C.generator:i===0?C.provider:C.text;text(slide,"mbpp-val-"+r+"-"+i,val,x+10,y+10,widths[i]-20,82,i===0?"13pt":"11pt",color,i===0);x+=widths[i];});});
   box(slide,"mbpp-caution",70,548,1140,65,C.panel2,C.provider,12);
   text(slide,"mbpp-caution-text","Évaluateur commun : comparables sur MBPP/16 seulement. Sur /453 et /117, le score sémantique/global commun manque; ne pas combler cette absence.",90,563,1090,35,"12pt",C.text);
   notes(slide,["Comparer les trois stratégies sans agréger leurs échecs comme des zéros.","MBPP/453 direct : le détail du corps généré n'a pas été conservé dans l'ancien run; la syntaxe exacte n'est donc pas reconstructible.","MBPP/117 multi-agent : le verdict interne et celui de l'évaluateur commun diffèrent à cause d'une limite de quota."],["experiments/reports/mbpp-groq-desktop-audit-20261210.md — tableau recalculé et analyse par instance.","experiments/reports/finalization-20261210.md — synthèse finale."]);
 } else if(index===19){
   const xs=[70,354,638,922],ws=[265,265,265,286],heads=["Instance","Reference","Direct","Multi-agent"];
   heads.forEach((v,i)=>{rect(slide,"he-head-"+i,xs[i],172,ws[i],40,C.panel2);text(slide,"he-head-txt-"+i,v,xs[i]+10,178,ws[i]-20,27,"12pt",i===3?C.generator:C.text,true);});
   const rr=[
    ["HE/127","75 / 50 %\nlignes / branches","5/5; commun\n96,75 global","Run 04:55 : UNCERTAIN interne; 100 tech, 25 sém. Un autre run 16:13 répare 4/5 → 5/5"],
    ["HE/124","87,5 / 75 %\nlignes / branches","5/6; critique commun\nincomplet (HTTP 400)","4/4; commun accepté\n94,5 global · 78 sém."],
    ["HE/130","88,89 / 83,33 %\nlignes / branches","5/5; commun accepté\n96,25 global","Meilleur candidat 2/2; commun accepté 95,5. Run en erreur après quota"],
   ];
   rr.forEach((r,j)=>r.forEach((v,i)=>{rect(slide,"he-cell-"+j+"-"+i,xs[i],212+j*103,ws[i],103,j%2===0?C.bg2:C.bg,C.rule);text(slide,"he-val-"+j+"-"+i,v,xs[i]+9,221+j*103,ws[i]-18,85,i===0?"12pt":"10.5pt",i===3?C.generator:C.text,i===0);}));
   text(slide,"he-lesson","Qualité du meilleur candidat et statut opérationnel du workflow sont deux dimensions distinctes",82,548,1100,44,"13pt",C.provider,true);
   notes(slide,["Les trois lignes proviennent du lot archivés de 10 décembre; ne pas les confondre avec l'étude de réparation du run 16:13.","Pour HumanEval/130, le candidat meilleur évalué communément reste accepté bien qu'une génération ultérieure ait échoué après quota."],["experiments/reports/finalization-20261210.md — pilotes HumanEval/127,124,130 et résultats canoniques.","experiments/reports/humaneval-groq-desktop-audit-20261210.md — lot 03:xx distinct."]);
 } else if(index===20){
   const cards=[
    ["AVANT","4 / 5","tests réussis avant réparation",C.red],
    ["APRÈS","5 / 5","tests réussis sur le candidat réparé",C.human],
    ["MUTATION","3 / 3","globaux tués · 1 / 1 incrémental",C.critic],
   ];
   cards.forEach((a,i)=>{const x=80+i*380;box(slide,"repair-kpi-"+i,x,175,334,144,C.panel,a[3],15);text(slide,"repair-label-"+i,a[0],x+18,190,290,24,"12pt",a[3],true);text(slide,"repair-value-"+i,a[1],x+18,222,290,55,"28pt",C.text,true);text(slide,"repair-desc-"+i,a[2],x+18,281,292,28,"12pt",C.muted);});
   box(slide,"repair-chain",80,357,1090,96,C.panel2,C.generator,15);
   text(slide,"repair-chain-title","Échec concret  →  cible de réparation  →  nouveau candidat  →  Pytest vert",101,377,1030,31,"16pt",C.generator,true,"center");
   text(slide,"repair-limit","Sur la replay archivée : branches encore manquantes 28→27 et 30; la réparation a corrigé l'échec sans atteindre 100 % de branches.",88,489,1085,52,"14pt",C.text);
   text(slide,"repair-proof","Une preuve d'autonomie sur une instance, pas une estimation de performance générale",88,566,1090,32,"13pt",C.muted,true);
   notes(slide,["Nommer le run exact 20261210T161313Z_desktop_4b693dbb.","La baseline manuelle et les copies temporaires ont montré l'effet de l'EIO de montage; le chemin court a permis le replay sans modification des archives."],["experiments/benchmark-pipeline/20261210T161313Z_desktop_4b693dbb — résultats rapportés et artefacts du run.","E:\\Temp\\smarttest-he127-replay-f4e59f04 — replay validé par l'utilisateur."]);
 } else if(index===21){
   const comp=[
    ["Baseline projet","24 / 24","tests existants réussis",C.executor],
    ["Candidat","4 générés","1 unitaire · 3 intégration",C.generator],
    ["Exécution","26 / 28","2 échecs attribuables aux tests",C.red],
   ];
   comp.forEach((a,i)=>{const x=78+i*376;box(slide,"hex-kpi-"+i,x,175,340,135,C.panel,a[3],14);text(slide,"hex-label-"+i,a[0],x+18,189,300,25,"12pt",a[3],true);text(slide,"hex-val-"+i,a[1],x+18,223,300,43,"25pt",C.text,true);text(slide,"hex-copy-"+i,a[2],x+18,270,300,25,"11pt",C.muted);});
   panel(slide,78,351,520,159,"Défauts du test","Import jwt absent des dépendances du projet; un modèle créé sans champ requis created_at",C.red,"hex-fail-test");
   panel(slide,638,351,520,159,"Erreur d'orchestration","Le routeur a étiqueté les échecs environment_error malgré les repair_targets du Critique",C.critic,"hex-router");
   text(slide,"hex-honest","Résultat non accepté; cette étude documente l'attribution et l'accessibilité HITL, pas un succès de réparation après correctif",88,548,1090,48,"12pt",C.muted,true);
   notes(slide,["Le run e845b2012ebc48b6 a 24/24 sur baseline et 26/28 dans le candidat.","Les deux causes étaient un import introduit par le test et un objet ORM incomplet; l'infrastructure n'était pas en panne.","Ne pas présenter cette exécution comme acceptée."],["experiments/projects/hexagonal-architecture/e845b2012ebc48b6 — artefacts du run.","Conversation de diagnostic utilisateur du 11 décembre 2026.","agents/generic_pipeline.py et graph/generic_workflow.py — corrections de classification et de routage partagées."]);
 } else if(index===22){
   const events=[
    ["1","Analyste","plan et scénarios",C.analyst],
    ["2","Générateur","tests v0 / réparation",C.generator],
    ["3","Exécuteur","Pytest + couverture",C.executor],
    ["4","Critique","preuves + cibles",C.critic],
    ["après run","HITL","édition / revalidation",C.human],
   ];
   events.forEach((a,i)=>{const y=172+i*76;ellipse(slide,"trace-dot-"+i,86,y+10,22,22,a[3]);if(i<4)rect(slide,"trace-line-"+i,96,y+32,2,40,C.rule);text(slide,"trace-order-"+i,a[0]==="après run"?a[0]:"Étape "+a[0],126,y+1,120,25,"11pt",C.faint,true);text(slide,"trace-agent-"+i,a[1],257,y+1,210,25,"14pt",a[3],true);text(slide,"trace-desc-"+i,a[2],478,y+1,350,25,"12pt",C.text);});
   panel(slide,862,186,318,182,"Télémétrie","Durées LLM et Docker\nAppels logiques et tentatives\nTokens et retries\nAttente quota et annulation",C.provider,"trace-telemetry");
   panel(slide,862,390,318,182,"Artefacts","Prompts et réponses\nExecution-result / pytest\ncoverage + mutation + holdout\nversions et fingerprints HITL",C.executor,"trace-artifacts");
   notes(slide,["L'historique LangGraph n'est pas écrasé par les événements d'édition humaine.","Les durées et compteurs restent des dimensions séparées; les traces historiques sans usage tokens demeurent incomplètes."],["tools/llm_usage.py — compteurs et temps.","desktop/backend/app/benchmarks.py — événements et artefacts.","experiments/reports/humaneval-groq-desktop-audit-20261210.md — limites de télémétrie."]);
 } else if(index===23){
   const items=[
    ["Code source","agents ne modifient pas le dépôt évalué",C.generator],
    ["Runner","Docker isolé, tests sans réseau, ressources bornées",C.executor],
    ["Secrets","valeurs masquées; clés distantes dans le coffre système",C.provider],
    ["Git","clonage local et lecture; aucune écriture vers GitHub distant",C.human],
    ["Historique","runs, prompts, preuves et décisions conservés",C.neutral],
   ];
   items.forEach((a,i)=>{const y=166+i*83;box(slide,"safe-row-"+i,82,y,1112,68,C.panel,C.rule,12);rect(slide,"safe-accent-"+i,82,y,5,68,a[2]);text(slide,"safe-name-"+i,a[0],105,y+12,205,40,"15pt",a[2],true);text(slide,"safe-desc-"+i,a[1],330,y+12,822,40,"14pt",C.text);});
   notes(slide,["Distinguer permissions de l'agent et contrôle de l'utilisateur du projet local/cloné.","La sécurité Docker réduit le risque sans promettre une isolation absolue du noyau."],["README.md — sécurité du runner et limites Docker.","desktop/backend/app/core.py — accès projet et opérations HITL.","desktop/package.json — coffre système pour credentials."]);
 } else if(index===24){
   panel(slide,70,172,532,182,"Ce que le pilote établit","Une réparation autonome réelle sur HumanEval/127\nDes réussites Multi-agent sur certaines tâches MBPP\nUne intégration Desktop et une traçabilité des candidats",C.human,"limits-established");
   panel(slide,678,172,532,182,"Ce qu'il n'établit pas","Généralisation statistique à tous les projets\nSupériorité globale sur six instances\nIndépendance forte du holdout public\nRésultats SWE-bench complets",C.red,"limits-open");
   const next=[
    ["1","Répéter","3+ répétitions par instance, ordre permuté",C.provider],
    ["2","Élargir","Corpus de projets Python et environnements variés",C.analyst],
    ["3","Stabiliser","Images SWE-bench et stockage Docker",C.executor],
   ];
   next.forEach((a,i)=>{const x=86+i*378;box(slide,"next-step-"+i,x,407,346,139,C.panel2,a[3],14);text(slide,"next-num-"+i,a[0],x+18,422,43,35,"17pt",a[3],true);text(slide,"next-head-"+i,a[1],x+72,422,230,28,"15pt",C.text,true);text(slide,"next-desc-"+i,a[2],x+20,466,305,58,"12pt",C.muted);});
   text(slide,"limits-note","Ne pas confondre métriques adaptées de génération de tests avec les scores officiels HumanEval, MBPP ou SWE-bench",88,584,1094,35,"13pt",C.provider,true);
   notes(slide,["Présenter les limites comme des questions scientifiques restantes.","Le rapport final cite un pilote de six tâches et avertit que l'échantillon ne permet pas de classement général."],["experiments/reports/finalization-20261210.md — limites restantes et protocole recommandé.","README.md — distinction du protocole adapté et des métriques officielles."]);
 } else if(index===25){
   const steps=[
    ["Inspecter","comprendre l'architecture et les contraintes",C.provider],
    ["Cibler","choisir des comportements prouvés et manquants",C.analyst],
    ["Valider","exécuter en isolation et expliquer les verdicts",C.executor],
    ["Décider","laisser l'utilisateur réviser et appliquer",C.human],
   ];
   steps.forEach((a,i)=>{const x=70+i*287;node(slide,x,224,248,128,a[0],a[1],a[2],"close-step-"+i);if(i<3)arrow(slide,"close-arrow-"+i,x+248,278,39,a[2]);});
   text(slide,"close-line","Des tests ciblés, des preuves auditables, une décision humaine",84,418,1100,60,"22pt",C.text,true,"center");
   box(slide,"close-q",450,526,380,67,C.panel2,C.provider,18);
   text(slide,"close-q-label","QUESTIONS",470,542,340,36,"18pt",C.provider,true,"center");
   notes(slide,["Conclure en reformulant le cycle de valeur.","Proposer une démonstration sobre : inspection, lancement sur une petite instance, lecture des agents, revalidation d'un candidat et revue des preuves."],["README.md — commandes d'inspection et de lancement.","experiments/reports/finalization-20261210.md — recommandations pour la suite."]);
 }
 return slide;
}

drawCover(1);
for(let i=1;i<S.length;i++) drawContentSlide(S[i],i+1);
if(presentation.slides.items.length!==25) throw new Error("Expected 25 slides, got "+presentation.slides.items.length);

await fs.mkdir(BUILD_DIR,{recursive:true});
for (const [i, slide] of presentation.slides.items.entries()) {
  const png = await presentation.export({ slide, format:"png", scale:1 });
  await fs.writeFile(path.join(BUILD_DIR,"slide-"+String(i+1).padStart(2,"0")+".png"),new Uint8Array(await png.arrayBuffer()));
}
const montage = await presentation.export({ format:"webp", montage:true });
await fs.writeFile(path.join(BUILD_DIR,"montage.webp"),new Uint8Array(await montage.arrayBuffer()));
const candidate = path.join(BUILD_DIR,"candidate.pptx");
await (await PresentationFile.exportPptx(presentation)).save(candidate);

const result = await finalizePresentation({
  workspaceDir:WORKSPACE,
  candidatePath:candidate,
  finalPath:FINAL_PPTX,
  pythonExecutable:"C:\\Program Files\\WindowsApps\\OpenAI.CodexPrimaryRuntime.v26-1207-868-0_26.1207.868.0_x64__3k8sg7r9htsxt\\dependencies\\python\\python.exe",
  integrityValidatorPath:path.join(SKILL_DIR,"container_tools","inspect_presentation_package_integrity.py"),
  layoutValidatorPath:path.join(SKILL_DIR,"container_tools","inspect_presentation_layout_geometry.py"),
  layoutArgs:["--expected-slide-size-emu","12192000,6858000","--validate-bullet-geometry"],
  requestedSlideCount:25,
  maxTotalSlideCount:25,
  requiredNativeTableOwnerSlides:[],
  fontPolicy:{basis:"design",families:[FONT]},
  verifyArtifactToolImport:true,
  receiptPath:path.join(BUILD_DIR,"validation-v3.json"),
});
console.log(JSON.stringify({slideCount:presentation.slides.items.length,font:FONT,final:result.finalPath,receipt:result.receiptPath}));

