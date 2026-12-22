import copy,re,hashlib,time,json
from pathlib import Path
import skillcode_bot as bot
from playwright.sync_api import expect
KEYS=list(bot.LEVEL_TO_RATING)
LABELS=['Beginning','Acceptable','Developing','Accomplished','Exemplary']
# Conservative defaults; instructor confirms the profile before sending.
SKILLS=['Identify the robot components','Identify the function of each robot component','Build the simple and complex structures','Utilize the different components of the robot effectively','Apply the mechanical concepts','Understand the programing functions','Apply the programming codes','Differentiate between the various programming codes.','Analyze the given data & Logic thinking in programming','Achieve the programming tasks','Work with classmates in teamwork','Communicate with classmates','Collaborate with classmates','Think out of the box (creativity)','Respect the coach’s instructions','Ability to Solve the problems','Express and share the ideas','Proactive Learner','Responsibility and commitment','Leadership']
def norm(s): return re.sub(r'[^a-z0-9]','',s.lower())
profiles={k:{norm(s):v for s,v in zip(SKILLS, scores)} for k,scores in zip(KEYS,[[5,5,5,5,4,5,5,5,4,5,5,5,5,4,5,5,5,5,5,4],[4,4,4,4,3,4,4,4,3,4,4,4,4,3,4,4,4,4,4,3],[3,3,3,3,3,3,3,3,3,3,4,4,4,3,4,3,3,3,3,3]])}
NOTES={'excellent':['Continue challenging yourself with new robotics and programming tasks.','Keep developing your creativity and independent problem-solving skills.','Maintain your strong effort and explore new ways to build and program robots.','Continue practising advanced concepts and sharing your ideas confidently.'], 'normal':['Regular practice will help strengthen your robotics and programming skills.','Keep practising the concepts covered in class and ask questions when needed.','Focus on completing tasks independently and checking your solutions.','Continue developing your logical thinking through consistent practice.'], 'needs_improvement':['Focus on practising the basic robotics and programming concepts step by step.','Ask for support when needed and practise the activities regularly.','Work on understanding each instruction before moving to the next task.','Consistent practice and attention to the lesson will support your progress.']}
def fill(page,r,profile,checkpoint=None):
    check=checkpoint or (lambda: None)
    check()
    from urllib.parse import urlsplit
    import unicodedata
    def identity(text):
        return ''.join(c for c in unicodedata.normalize('NFKC', text).casefold() if c.isalnum())
    page.goto(r['feedback_url'],wait_until='domcontentloaded')
    check()
    cells=page.locator('tbody td.skillRatingSkillCol')
    cells.first.wait_for(timeout=20000)
    expected=urlsplit(r['feedback_url']); actual=urlsplit(page.url)
    if (expected.scheme,expected.netloc,expected.path.rstrip('/')) != (actual.scheme,actual.netloc,actual.path.rstrip('/')):
        raise ValueError(f'Unexpected report URL: expected {expected.path}, got {actual.path}')
    header=page.locator('.contentSection.modernFormWrapper .courseHeader')
    header.wait_for(state='visible',timeout=20000)
    expected_name=identity(r['student_name'])
    if not expected_name: raise ValueError('Missing student name')
    # Wait for the SPA to render the correct report title, not a stale title.
    import time
    deadline=time.monotonic()+10
    while True:
        before=time.monotonic();check();deadline+=time.monotonic()-before
        title=header.inner_text().strip()
        if identity(title) in (expected_name,expected_name+'report'): break
        if time.monotonic()>=deadline:
            raise ValueError(f'Student identity mismatch: expected {r["student_name"]!r}, got {title!r}')
        page.wait_for_timeout(200)
    expect(cells).to_have_count(len(profile),timeout=20000)
    seen=set(); chosen=[]
    for cell in cells.all():
        check()
        skill=cell.inner_text().strip(); k=norm(skill)
        if k not in profile or k in seen: raise ValueError('Unknown or duplicate skill: '+skill)
        seen.add(k); row=cell.locator('xpath=..'); buttons=row.locator('button.skillRatingCircleBtn')
        score=profile[k]
        if type(score) is not int or not 1<=score<=5: raise ValueError('Invalid rating: '+skill)
        label=LABELS[score-1]
        if buttons.count()!=5: raise ValueError('Unexpected rating controls: '+skill)
        actual_labels=[button.get_attribute('aria-label') or '' for button in buttons.all()]
        # Normalize punctuation and spacing, but verify every level in the row.
        mapping={}
        for i,raw in enumerate(actual_labels):
            matches=[level for level in LABELS if norm(raw)==k+norm(level)]
            if len(matches)!=1 or matches[0] in mapping:
                raise ValueError(f'Rating label mismatch: {skill}; expected {label}; actual labels={actual_labels!r}')
            mapping[matches[0]]=i
        if set(mapping)!=set(LABELS): raise ValueError('Incomplete rating labels: '+skill)
        chosen.append((row,buttons.nth(mapping[label])))
    if seen!=set(profile): raise ValueError('Skill list differs from approved profile')
    for row,target in chosen:
        check()
        if target.get_attribute('aria-pressed')!='true': target.click()
        expect(target).to_have_attribute('aria-pressed','true')
        expect(row.locator('button.skillRatingCircleBtn[aria-pressed="true"]')).to_have_count(1)
    check()
    textarea=page.locator('textarea[name="description"]:visible')
    expect(textarea).to_have_count(1)
    textarea.fill(r['_note']); expect(textarea).to_have_value(r['_note'])
    for row,target in chosen:
        check()
        expect(target).to_have_attribute('aria-pressed','true')
        expect(row.locator('button.skillRatingCircleBtn[aria-pressed="true"]')).to_have_count(1)
    return len(chosen)
def resources():
    def read(path):
        try: return Path(path).read_text().strip()
        except OSError: return ''
    def mb(value):
        return round(int(value)/1048576,1) if value.isdigit() else None
    return {'memory_mb':mb(read('/sys/fs/cgroup/memory.current') or read('/sys/fs/cgroup/memory/memory.usage_in_bytes')),'limit_mb':mb(read('/sys/fs/cgroup/memory.max') or read('/sys/fs/cgroup/memory/memory.limit_in_bytes')),'memory_events':read('/sys/fs/cgroup/memory.events'),'cpu_stat':read('/sys/fs/cgroup/cpu.stat'),'engine':'Chromium'}

def validate_backup(value):
    if not isinstance(value,dict) or value.get('format')!='skillcode-v5': raise ValueError('Invalid backup format')
    candidate=value['state']
    if set(candidate)!= {'months','profiles'}: raise ValueError('Invalid workspace')
    for period,m in candidate['months'].items():
        if not re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])',period): raise ValueError('Invalid month')
        if not isinstance(m['progress'],dict) or not isinstance(m['rows'],list): raise ValueError('Invalid month data')
        for r in m['rows']:
            bot.parse_sample(r['feedback_url'])
            if r['level'] not in KEYS or not r['student_name'] or not r['class_name']: raise ValueError('Invalid student')
        for k in KEYS:
            if not m['notes'][k] or not all(isinstance(n,str) and n.strip() for n in m['notes'][k]): raise ValueError('Invalid notes')
    return copy.deepcopy(candidate)

