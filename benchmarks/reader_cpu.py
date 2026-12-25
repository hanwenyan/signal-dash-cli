"""Owned curses input during real CPU-bound article wrapping, not native paint.

Finite generated inputs, no network/private data or artificially held worker.
The installed reader's cooperative CPU pauses remain part of the measured work.
Parent and child use the same host monotonic clock to prove that input was sent
during the instrumented formatter call. Timing is diagnostic, not a CI budget.
"""
import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import statistics
import sys
import tempfile
import textwrap
import time
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import reader_work
from test_dashboard import TerminalHarness


def body_text(kind, size):
    unit={'token':'A', 'hyphens':'alpha-beta--gamma-', 'paragraph':'A complete article paragraph. '}[kind]
    return (unit*((size+len(unit)-1)//len(unit)))[:size]


def complete_probe(kind, size, strategy):
    """Whole wrapping cost/parity, separate from concurrent input measurements."""
    value=body_text(kind,size)
    wrapper=(textwrap.TextWrapper(width=106) if strategy=='stdlib'
             else reader_work._Wrapper(106,lambda:None))
    started=time.perf_counter()
    chunks=wrapper._split_chunks(value)
    split_ms=(time.perf_counter()-started)*1000
    started=time.perf_counter()
    lines=wrapper._wrap_chunks(chunks)
    return {'kind':kind,'size':size,'strategy':strategy,'split_ms':split_ms,
            'wrap_ms':(time.perf_counter()-started)*1000,'lines':len(lines),
            'complete_sha256':hashlib.sha256(repr(lines).encode()).hexdigest()}


def preparation_cost(sizes=(32768,1024*1024), repetitions=3):
    """Fixed complete work; the control removes only the reader CPU pauses."""
    if (type(repetitions) is not int or not 1<=repetitions<=5 or not 1<=len(sizes)<=3
            or any(type(size) is not int or not 32768<=size<=4*1024*1024 for size in sizes)):
        raise ValueError('one to three sizes 32 KiB..4 MiB; repetitions 1..5')
    reports=[]
    for size in sizes:
        for kind in ('token','hyphens','paragraph'):
            body='<p>OWN_START</p><p>'+body_text(kind,size)+'</p><p>OWN_END</p>'
            expected=None
            for cooperative in (False,True):
                samples=[]
                patch=contextlib.nullcontext() if cooperative else mock.patch.object(
                    reader_work,'_ReaderCheck',side_effect=lambda job:job.check)
                with patch:
                    for _ in range(repetitions):
                        job=reader_work.BodyJob(width=106,body=body,digest=reader_work.body_digest(body))
                        wall,cpu=time.perf_counter(),time.thread_time()
                        result=reader_work.prepare(job,dashboard.reader_body_text)
                        samples.append({'wall_ms':(time.perf_counter()-wall)*1000,
                                        'thread_cpu_ms':(time.thread_time()-cpu)*1000})
                        assert result is not None and result.readable and result.reusable
                        assert job.body==body and not job.cancelled.is_set()
                        complete=hashlib.sha256(repr(result).encode()).hexdigest()
                        if expected is None:expected=complete
                        assert complete==expected,'reader CPU policy changed full output'
                reports.append({'kind':kind,'size':size,'cooperative':cooperative,'samples':samples,
                                'summary':{key:statistics.median(row[key] for row in samples)
                                           for key in ('wall_ms','thread_cpu_ms')},
                                'complete_sha256':complete})
    return reports


def cpu_probe(kind='token', size=1024*1024, action='navigate', width=180, strategy='current'):
    if kind not in {'token', 'hyphens', 'paragraph'} or action not in {'navigate', 'quit'}:
        raise ValueError('unknown CPU reader scenario')
    if not 32768 <= size <= 4*1024*1024 or width not in (96, 180):
        raise ValueError('CPU reader fixture outside its finite bounds')
    if strategy not in {'current','stdlib'}:
        raise ValueError('unknown reader tokenizer')
    big='<p>OWN_CPU_START</p><p>'+body_text(kind,size)+'</p><p>OWN_CPU_END</p>'
    with tempfile.TemporaryDirectory(prefix='signal-dash-reader-cpu-') as directory:
        root=Path(directory)
        fixture,cache=root/'posts.json',root/'cache.sqlite3'
        fixture.write_text(json.dumps([{'title':'ARTICLE_A','body':'OWN_A_BODY'},
                                       {'title':'ARTICLE_B','body':big},
                                       {'title':'ARTICLE_C','body':'OWN_C_BODY'}]))
        bootstrap=f'''
import curses, fcntl, json, struct, textwrap, threading, time
import dashboard, reader_work
fcntl.ioctl(1,dashboard.termios.TIOCSWINSZ,struct.pack('HHHH',40,{width},0,0))
if {strategy!r}=='stdlib':
    reader_work._Wrapper._split=textwrap.TextWrapper._split
stats,workers={{'cancelled':0,'body_visible':False}},[]
original_wrap,original_read,original_draw=reader_work._Wrapper.wrap,dashboard.InputReader.read,dashboard.draw
original_prepare,original_init=reader_work.prepare,dashboard.BackgroundWorker.__init__
def init(self,*args,**kwargs):
    original_init(self,*args,**kwargs);workers.append(self)
def wrap(self,text):
    if len(text)<32768:
        return original_wrap(self,text)
    stats['work_started_ns']=time.monotonic_ns()
    print('READER_CPU_WORK_STARTED',flush=True)
    try:
        return original_wrap(self,text)
    finally:
        stats['work_finished_ns']=time.monotonic_ns()
def prepare(job,*args):
    outcome=original_prepare(job,*args)
    if job.cancelled.is_set():
        stats['cancelled']+=1
    return outcome
def read(self,*args,**kwargs):
    key=original_read(self,*args,**kwargs)
    if (key==curses.KEY_DOWN and 'work_started_ns' in stats or key==ord('q')) and 'input_decoded_ns' not in stats:
        stats['input_decoded_ns']=time.monotonic_ns()
    return key
def draw(*args,**kwargs):
    result=original_draw(*args,**kwargs)
    title=args[3][args[4]]['title'] if args[3] else ''
    if title=='ARTICLE_C' and 'own_draw_ns' not in stats:
        cells='\\n'.join(args[0].instr(row,0,{width}-1).decode('utf-8','replace') for row in range(40))
        stats['body_visible']='OWN_C_BODY' in cells
        stats['own_draw_ns']=time.monotonic_ns()
        print('READER_CPU_NEXT_BODY',flush=True)
    return result
reader_work._Wrapper.wrap,reader_work.prepare=wrap,prepare
dashboard.InputReader.read,dashboard.draw,dashboard.BackgroundWorker.__init__=read,draw,init
dashboard.fetch_url=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('network forbidden'))
try:
    dashboard.main()
finally:
    stats['ui_finished_ns']=time.monotonic_ns()
    for worker in workers:
        for thread in worker.threads:
            thread.join(2)
    stats['workers_closed']=all(worker.closed and not worker.pending and not any(thread.is_alive() for thread in worker.threads) for worker in workers)
    print('READER_CPU_METRICS='+json.dumps(stats),flush=True)
'''
        compile(bootstrap,'<reader-cpu-probe>','exec')
        with TerminalHarness('--json',str(fixture),'--cache',str(cache),bootstrap=bootstrap) as terminal:
            terminal.read_until(b'OWN_A_BODY')
            terminal.write(b'\t\x1b[B')
            terminal.read_until(b'READER_CPU_WORK_STARTED')
            sent=time.monotonic_ns()
            terminal.write(b'\x1b[B' if action=='navigate' else b'q')
            if action=='navigate':
                terminal.read_until(b'READER_CPU_NEXT_BODY')
                terminal.write(b'q')
            try:
                terminal.read_until(b'READER_CPU_METRICS=')
                assert terminal.wait()==0,'owned CPU reader failed'
            except AssertionError as error:
                raise AssertionError(f'{error}; owned exit={terminal.process.poll()}; '
                                     f'fixture tail={bytes(terminal.output[-1800:])!r}') from error
            assert b'ResourceWarning' not in terminal.output
            stats=json.loads(terminal.output.split(b'READER_CPU_METRICS=',1)[1].splitlines()[0])
        with contextlib.closing(dashboard.open_cache(cache)) as connection:
            rows=connection.execute('SELECT data,read FROM items ORDER BY position').fetchall()
            assert json.loads(rows[1][0])['body']==big
            flags={json.loads(data)['title']:read for data,read in rows}
        assert stats['workers_closed']
        if action=='navigate':
            assert stats['body_visible']
        end=stats['own_draw_ns'] if action=='navigate' else stats['ui_finished_ns']
        return {'kind':kind,'size':size,'action':action,'width':width,'strategy':strategy,
                'input_during_work':stats['work_started_ns']<=sent<=stats['work_finished_ns'],
                'sent_to_draw_or_exit_ms':(end-sent)/1e6,
                'sent_to_decode_ms':(stats['input_decoded_ns']-sent)/1e6,
                'format_ms':(stats['work_finished_ns']-stats['work_started_ns'])/1e6,
                'flags':flags,'body_preserved':True,**stats}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=3)
    parser.add_argument('--strategy',choices=('current','stdlib'),default='current')
    parser.add_argument('--complete',action='store_true',help='also compare complete wrapping cost and hashes')
    parser.add_argument('--capture',action='store_true',help='include loading/complete/error cell captures for a long paragraph')
    parser.add_argument('--prepare-cost',action='store_true',help='separate whole-article completion cost/parity with and without reader CPU pauses')
    parser.add_argument('--sizes',type=int,nargs='+',default=[128*1024,1024*1024])
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if not 1<=args.samples<=5 or len(args.sizes)>3 or any(not 32768<=size<=4*1024*1024 for size in args.sizes):
        parser.error('samples 1..5; one to three sizes, each 32 KiB..4 MiB')
    if args.output and not args.output.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()):
        parser.error('output must be in the system temporary directory')
    samples=[cpu_probe(kind,size,action,strategy=args.strategy) for size in args.sizes
             for kind in ('token','hyphens','paragraph') for action in ('navigate','quit')
             for _ in range(args.samples)]
    summary=[]
    for size in args.sizes:
        for kind in ('token','hyphens','paragraph'):
            for action in ('navigate','quit'):
                rows=[r for r in samples if (r['size'],r['kind'],r['action'])==(size,kind,action)]
                valid=[r for r in rows if r['input_during_work']]
                summary.append({'size':size,'kind':kind,'action':action,
                                'input_during_work':len(valid),
                                'median_ms':statistics.median(r['sent_to_draw_or_exit_ms'] for r in valid) if valid else None,
                                'max_ms':max((r['sent_to_draw_or_exit_ms'] for r in valid),default=None)})
    report={'scope':__doc__,'python':sys.version.split()[0],'strategy':args.strategy,
            'source_hashes':{name:hashlib.sha256(Path(dashboard.__file__).with_name(name).read_bytes()).hexdigest()
                             for name in ('dashboard.py','reader_work.py','item_store.py')},
            'summaries':summary,'samples':samples}
    if args.prepare_cost:
        report['preparation_cost']=preparation_cost(args.sizes,args.samples)
    if args.complete:
        report['complete_samples']=[complete_probe(kind,size,strategy) for size in args.sizes
                                    for kind in ('token','hyphens','paragraph')
                                    for _ in range(args.samples) for strategy in ('stdlib','current')]
        for size in args.sizes:
            for kind in ('token','hyphens','paragraph'):
                assert len({r['complete_sha256'] for r in report['complete_samples']
                            if (r['size'],r['kind'])==(size,kind)})==1,'complete wrapping differs'
    if args.capture:
        from benchmarks.reader_first_open import capture
        report['frames']=capture({'title':'Long articles stay navigable while preparing','source':'Fixture',
                                  'body':'<p>OWN_CONTEXT '+('Complete long-word context with 日本語. '*1200)+'</p>',
                                  'image':'https://fixture.invalid/image.png','url':'https://fixture.invalid/article'})
    if args.output:
        args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({key:value for key,value in report.items() if key not in {'samples','complete_samples','frames'}},indent=2))


if __name__=='__main__':
    main()
