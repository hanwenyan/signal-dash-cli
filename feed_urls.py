"""Resolve Atom's XML-scoped HTTP references without dereferencing anything."""
import html
from html.parser import HTMLParser
import re
from urllib.parse import urldefrag, urljoin, urlsplit

XML_BASE='{http://www.w3.org/XML/1998/namespace}base'
ATOM='{http://www.w3.org/2005/Atom}'
XHTML='{http://www.w3.org/1999/xhtml}'
MEDIA='{http://search.yahoo.com/mrss/}'
MAX_BASE_CHARS=8192
MAX_URI_EXPANSION_BYTES=8*1024*1024
_SCHEME=re.compile(r'[A-Za-z][A-Za-z0-9+.-]*:')
_URL_ATTRIBUTE=re.compile(r'''(?<=[\s/'"])(?:href|src)(?=[\s=])''',re.IGNORECASE)
_ABSOLUTE_VALUE=re.compile(r'''\s*=\s*['"]?[A-Za-z][A-Za-z0-9+.-]*:''')
_PROBE_CHARS=65536
_PROBE_ATTRIBUTE_CHARS=512


class RewriteBudget:
    def __init__(self):self.remaining=MAX_URI_EXPANSION_BYTES
    def charge(self,before,after):
        self.remaining-=max(0,len(after.encode('utf-8'))-len(before.encode('utf-8')))
        if self.remaining<0:
            raise ValueError('Atom URI expansion exceeds its resource limit; keeping cached content')


def base_uri(parent, value=None, budget=None):
    if len(parent)>MAX_BASE_CHARS or value is not None and len(value)>MAX_BASE_CHARS:
        raise ValueError('Atom URI base exceeds its resource limit; keeping cached content')
    try:
        result=urldefrag(urljoin(parent,value) if value is not None else parent)[0]
    except ValueError:
        raise ValueError('Atom has an invalid URI base; keeping cached content') from None
    if len(result)>MAX_BASE_CHARS:
        raise ValueError('Atom URI base exceeds its resource limit; keeping cached content')
    if value is not None and budget is not None:
        budget.charge(value,result)
    return result


def web_uri(base, value):
    """Only resolve nonempty relative web references; never create file access."""
    if not value or value!=value.strip():return value
    if _SCHEME.match(value):return value
    if len(value)>MAX_BASE_CHARS:
        raise ValueError('Atom resolved URI exceeds its resource limit; keeping cached content')
    try:
        context=urlsplit(base)
        if context.scheme not in {'http','https'} or not context.hostname:return value
        result=urljoin(base,value)
        parsed=urlsplit(result)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username is not None or parsed.password is not None:return value
        parsed.port
    except ValueError:return value
    if len(result)>MAX_BASE_CHARS:
        raise ValueError('Atom resolved URI exceeds its resource limit; keeping cached content')
    return result


def _video(value, valid_url):
    safe=valid_url(value or '')
    return safe if safe and urlsplit(safe).netloc=='v.redd.it' else ''


class _HTMLReferences(HTMLParser):
    """Edit only changed start tags; keep text, examples and comments intact.

    One complete fragment is fed once. The standard tokenizer supplies exact
    start offsets, avoiding guessed string matches inside escaped examples.
    XML Base inside escaped HTML is character data, not an XML ancestor.
    """
    def __init__(self,value,base,valid_url,check,budget):
        super().__init__(convert_charrefs=False)
        self.value,self.base,self.valid_url,self.check=value,base,valid_url,check
        self.budget=budget
        self.edits=[];self.original_video='';self.events=0;self.tag_offset=0

    def parse_starttag(self,index):
        self.tag_offset=index
        return super().parse_starttag(index)

    def handle_starttag(self,tag,attrs):
        self.events+=1
        if self.check is not None and self.events%64==0:self.check()
        field='href' if tag=='a' else 'src' if tag=='img' else ''
        if not field:return
        if tag=='a' and not self.original_video:
            self.original_video=_video(dict(attrs).get('href'),self.valid_url)
        updated=[(name,web_uri(self.base,value) if name==field and value is not None else value) for name,value in attrs]
        if updated==attrs:return
        raw=self.get_starttag_text()
        text='<'+tag+''.join(' '+name+(('="'+html.escape(value,quote=True)+'"') if value is not None else '') for name,value in updated)
        text+='/>' if raw.rstrip().endswith('/>') else '>'
        self.budget.charge(raw,text)
        self.edits.append((self.tag_offset,self.tag_offset+len(raw),text))

    handle_startendtag=handle_starttag


def _needs_html_rewrite(value,check):
    # Only prove that a rewrite is unnecessary; never infer HTML structure or
    # rewrite with regex. Encoded, relative, malformed or uncertain attributes
    # go through the real tokenizer. A single '=' is deliberate: HTMLParser's
    # handling of repeated '=' differs between supported Python versions.
    for start in range(0,len(value),_PROBE_CHARS):
        if check is not None:check()
        # Eight characters cover a name/lookahead straddling a chunk boundary.
        for number,match in enumerate(_URL_ATTRIBUTE.finditer(value,start,min(start+_PROBE_CHARS+8,len(value)))):
            if check is not None and number%64==0:check()
            if not _ABSOLUTE_VALUE.match(value,match.end(),min(match.end()+_PROBE_ATTRIBUTE_CHARS,len(value))):
                return True
    return False


def html_references(value,base,valid_url,check,budget):
    if not base:return value,''
    if check is not None:check()
    needed=_needs_html_rewrite(value,check)
    if check is not None:check()
    if not needed:return value,''
    parser=_HTMLReferences(value,base,valid_url,check,budget)
    parser.feed(value);parser.close()
    if check is not None:check()
    if not parser.edits:return value,parser.original_video
    parts=[];start=0
    for begin,end,replacement in parser.edits:
        parts.extend((value[start:begin],replacement));start=end
    parts.append(value[start:])
    return ''.join(parts),parser.original_video


def prepare_atom(entry,entry_base,valid_url,check=None,budget=None):
    """Resolve the entry's known URL fields; return old video identity per body."""
    pending=[(entry,entry_base,'')];changed=set();videos={};count=0
    budget=RewriteBudget() if budget is None else budget
    while pending:
        node,parent,field=pending.pop();count+=1
        if check is not None and count%64==0:check()
        base=parent if node is entry else base_uri(parent,node.get(XML_BASE),budget)
        if node.tag in {XHTML+'script',XHTML+'style'}:continue
        if node.tag in {ATOM+'content',ATOM+'summary'}:
            field=node.tag.removeprefix(ATOM)
            if node.get('type')=='html' and node.text:
                converted,video=html_references(node.text,base,valid_url,check,budget)
                videos[field]=video
                if converted!=node.text:node.text=converted;changed.add(field)
        attribute=('href' if node.tag in {ATOM+'link',XHTML+'a'} else 'src' if node.tag==XHTML+'img'
                   else 'url' if node.tag in {MEDIA+'content',MEDIA+'thumbnail'} else '')
        if node.tag==XHTML+'a' and field and not videos.get(field):
            videos[field]=_video(node.get('href'),valid_url)
        if attribute and attribute in node.attrib:
            old=node.attrib[attribute];new=web_uri(base,old)
            if new!=old:
                budget.charge(old,new)
                node.set(attribute,new)
                if field:changed.add(field)
        pending.extend((child,base,field) for child in reversed(node))
    return {field:videos.get(field,'') for field in changed}
