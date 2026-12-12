import { Presentation, PresentationFile } from "@oai/artifact-tool";
const p=Presentation.create({slideSize:{width:1280,height:720}});
const s=p.slides.add(); s.background.fill="#0B1020";
const sh=s.shapes.add({name:"test-title",geometry:"textbox",position:{left:50,top:50,width:400,height:70},fill:"none",line:{style:"solid",fill:"none",width:0}});
sh.text="SmartTest-AI"; sh.text.style={fontFamily:"Arial",fontSize:"32pt",bold:true,color:"#FFFFFF"};
await (await PresentationFile.exportPptx(p)).save(".codex-presentation-build/smoke.pptx");
