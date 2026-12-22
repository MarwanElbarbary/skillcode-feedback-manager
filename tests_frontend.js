// Offline tests for real dashboard control logic, using a tiny fake DOM.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync(__dirname+'/index.html','utf8');
const s=html.match(/<script>([\s\S]*)<\/script>/)[1];
const elements={};
for(const id of ['pauseJob','resumeJob','stopJob','jobHint'])elements[id]={disabled:true,textContent:''};
function el(tag,text){return {tag,text,className:'',children:[],dataset:{},append(...kids){this.children.push(...kids)},querySelectorAll(tag){return this.children.filter(c=>c.tag===tag)},classList:{contains(){return false}}}}
const context=vm.createContext({$:id=>elements[id],el,sessionLost:false,controlPending:false,current:{busy:false,connected:true,error:''}});
vm.runInContext(s.slice(s.indexOf('const confirmedStatus='),s.indexOf('function el(tag,text)')),context);
vm.runInContext(s.slice(s.indexOf('function updateControls(s)'),s.indexOf('function renderLive(s)')),context);
const state={busy:true,job:{action:'collect',can_control:true,pause_requested:false,paused:false,stop_requested:false}};
context.state=state;
const update=()=>vm.runInContext('updateControls(state)',context);
update();assert.equal(elements.pauseJob.disabled,false);assert.equal(elements.stopJob.disabled,false);assert.equal(elements.resumeJob.disabled,true);
state.job.pause_requested=true;state.job.paused=true;update();assert.equal(elements.pauseJob.disabled,true);assert.equal(elements.resumeJob.disabled,false);assert.equal(elements.stopJob.disabled,false);
state.job.stop_requested=true;update();assert.equal(elements.stopJob.disabled,true);assert.match(elements.jobHint.textContent,/Stop requested/);
state.job.can_control=false;state.busy=false;update();assert.equal(elements.pauseJob.disabled,true);
const r={student_name:'Mock student',feedback_url:'https://system.skill-code.com/classes/1/reports/2/student/3/add'};
context.r=r;
for(const [status,expected] of [['PENDING',['Mark success','Reset pending','Evaluate']],['FAILED_BEFORE_SUBMIT',['Mark success','Reset pending','Evaluate']],['UNCERTAIN',['Mark success','Reset pending']],['IN_FLIGHT',['Mark success','Reset pending']],['SUCCESS',[]],['SUCCESS_MANUAL',[]]]){
 context.status=status;
 const result=vm.runInContext('studentActions(r,status,"2026-12",true)',context);
 assert.deepEqual(Array.from(result.children[0].children.filter(x=>x.tag==='button'),x=>x.text),expected);
}
console.log('Dashboard control and per-student action tests passed.');
