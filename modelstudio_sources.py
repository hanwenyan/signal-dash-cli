"""Inert, bounded official Model Studio availability tables, grouped by day.

Availability in a listed deployment region is not an original worldwide model
release date. Read the supplied tables only; never scripts, media or model APIs.
"""
from collections import defaultdict
from datetime import date
import hashlib
import html
from html.parser import HTMLParser
import json
import re


URLS = {'modelstudio-models':'https://www.alibabacloud.com/help/en/model-studio/newly-released-models'}
PARSER_VERSION = '1'
MAX_BYTES = 1024 * 1024
MAX_ROWS = 2000
MAX_DAYS = 500
MAX_TEXT = 1024 * 1024
MAX_NOTE_CHARS = 8000
_VOID = {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}
_HIDDEN = {'script','style','nav','aside','footer','button','svg','noscript','template'}
_BREAKS = {'p','div','li','pre','blockquote','br','code'}
_HEADERS = (('Model type','Date','Service scope','Model ID','Description'),
            ('Model type','Date','Model ID','Description'))
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}')


def _error():
    return ValueError('Model Studio availability tables have an unsupported or conflicting structure; keeping cached content')


def _plain(value):
    return ' '.join(''.join(char for char in value if char.isspace()
                           or ord(char)>=32 and not 127<=ord(char)<=159).split())


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack,self.records,self.regions = [],{},set()
        self.root_depth,self.roots,self.root_closed = None,0,False
        self.heading,self.region,self.table,self.row,self.cell,self.code = None,'',None,None,None,None
        self.nodes = self.text_size = self.rows = 0

    def handle_starttag(self,tag,attrs):
        attrs = dict(attrs)
        hidden = bool(self.stack and self.stack[-1][1]) or tag in _HIDDEN or 'hidden' in attrs or attrs.get('aria-hidden')=='true'
        if not hidden and tag=='article' and 'markdown-body' in attrs.get('class','').split():
            self.roots += 1
            if self.roots!=1:
                raise _error()
            self.root_depth = len(self.stack)+1
        if len(self.stack)>=128:
            raise _error()
        self.nodes += 1
        if self.nodes>30000:
            raise _error()
        if self.root_depth is not None and not hidden:
            if self.cell is not None and tag in _BREAKS:
                self.cell['text'].append(' ')
            if tag=='h4':
                if self.heading is not None or self.table is not None:
                    raise _error()
                self.heading = []
            elif tag=='table':
                if self.table is not None or not self.region or self.region in self.regions or len(self.regions)>=32:
                    raise _error()
                self.regions.add(self.region)
                self.table = {'header':None,'rows':0}
            elif tag=='tr' and self.table is not None:
                if self.row is not None:
                    raise _error()
                self.row = []
            elif tag in {'td','th'} and self.table is not None:
                if self.row is None or self.cell is not None or attrs.get('rowspan','1')!='1' or attrs.get('colspan','1')!='1':
                    raise _error()
                self.cell = {'tag':tag,'text':[],'models':[]}
                self.row.append(self.cell)
            elif tag=='code' and self.cell is not None:
                if self.code is not None:
                    raise _error()
                self.code = []
        if tag not in _VOID:
            self.stack.append((tag,hidden))

    def handle_endtag(self,tag):
        if tag in _VOID:
            return
        index = next((index for index in range(len(self.stack)-1,-1,-1) if self.stack[index][0]==tag),None)
        if index is None:
            if self.root_depth is not None:
                raise _error()
            return
        if self.root_depth is not None and index!=len(self.stack)-1:
            raise _error()
        if self.root_depth is not None and not self.stack[index][1]:
            if self.cell is not None and tag in _BREAKS:
                self.cell['text'].append(' ')
            if tag=='h4' and self.heading is not None:
                self.region = _plain(''.join(self.heading))
                self.heading = None
                if not 1<=len(self.region)<=100:
                    raise _error()
            elif tag=='code' and self.code is not None:
                self.cell['models'].append(_plain(''.join(self.code)))
                self.code = None
            elif tag in {'td','th'} and self.cell is not None:
                self.cell['text'] = _plain(''.join(self.cell['text']))
                self.cell = None
            elif tag=='tr' and self.row is not None:
                self.finish_row()
                self.row = None
            elif tag=='table' and self.table is not None:
                if self.row is not None or not self.table['rows']:
                    raise _error()
                self.table = None
        del self.stack[index:]
        if self.root_depth is not None and len(self.stack)<self.root_depth:
            if self.table is not None or self.heading is not None or self.cell is not None:
                raise _error()
            self.root_depth,self.root_closed = None,True

    def handle_data(self,data):
        if self.root_depth is None or self.stack[-1][1]:
            return
        self.text_size += len(data)
        if self.text_size>MAX_TEXT:
            raise _error()
        if self.heading is not None:
            self.heading.append(data)
        if self.cell is not None:
            self.cell['text'].append(data)
        if self.code is not None:
            self.code.append(data)

    def finish_row(self):
        cells = self.row
        if self.cell is not None or self.code is not None or not cells:
            raise _error()
        text = tuple(cell['text'] for cell in cells)
        if all(cell['tag']=='th' for cell in cells):
            if self.table['header'] is not None or text not in _HEADERS:
                raise _error()
            self.table['header'] = text
            return
        if self.table['header'] is None or len(cells) not in {4,5} or any(cell['tag']!='td' for cell in cells):
            raise _error()
        kind,day,model_text,description = text[0],text[1],text[-2],text[-1]
        scope = text[2] if len(cells)==5 else ''
        models = tuple(dict.fromkeys(cells[-2]['models']))
        if (not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}',day)
                or not 1<=len(kind)<=256 or len(scope)>128 or not 1<=len(model_text)<=2048
                or not 1<=len(description)<=20000 or not 1<=len(models)<=16
                or any(not _MODEL.fullmatch(model) for model in models)):
            raise _error()
        try:
            date.fromisoformat(day)
        except ValueError:
            raise _error() from None
        self.rows += 1
        self.table['rows'] += 1
        if self.rows>MAX_ROWS:
            raise _error()
        record = (self.region,scope,models,kind,model_text,description)
        key = (self.region,day,scope,tuple(sorted(models)))
        if key in self.records and self.records[key]!=record:
            raise _error()
        self.records[key] = record


def parse_updates(provider,payload):
    if provider not in URLS:
        raise ValueError('unknown Model Studio availability provider')
    if len(payload)>MAX_BYTES:
        raise ValueError('Model Studio availability index exceeds 1 MiB; keeping cached content')
    parser = _Tables()
    parser.feed(payload.decode('utf-8'))
    parser.close()
    if parser.roots!=1 or not parser.root_closed or not parser.records:
        raise _error()
    days = defaultdict(list)
    for (_,day,_,_),record in parser.records.items():
        days[day].append(record)
    if len(days)>MAX_DAYS:
        raise _error()
    items = []
    for day,records in sorted(days.items(),reverse=True):
        records.sort()
        models = list(dict.fromkeys(model for record in records for model in record[2]))
        title = ', '.join(models[:2]) + (f' +{len(models)-2}' if len(models)>2 else '')
        parts = [f'Availability day: {day}',
                 'Official Alibaba Cloud Model Studio availability notes. Dates refer to the listed deployment '
                 'regions, not necessarily a model\'s first worldwide release. Partner models may also appear.']
        for region,scope,_,kind,model_text,description in records:
            parts.append(f'{region} · {scope or "service scope not supplied"}\n{model_text}\nType: {kind}\n{description}')
        full = '\n\n'.join(parts)
        digest = hashlib.sha256(json.dumps([day,records],ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
        note = 'Open original for the publisher\'s shared availability table. No linked pages, media or model APIs were requested.'
        if len(full)>MAX_NOTE_CHARS:
            full = full[:MAX_NOTE_CHARS].rsplit(' ',1)[0]+'…'
            note = 'Excerpt shortened; open original for the complete shared availability table. No model API was called.'
        items.append({'id':'modelstudio:'+day,'title':title[:180],'published':day,'url':URLS[provider],
                      'body':html.escape(full+'\n\n'+note),'_kind':'release-note',
                      '_date_basis':'publisher availability day','_note_digest':digest,
                      '_availability_rows':str(len(records))})
    return items
