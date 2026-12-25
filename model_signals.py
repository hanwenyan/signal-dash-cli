"""Explainable model-announcement headline hints, not verified AI releases.

Only AI updates uses these rules, on Business & finance sources. Headline
words, not publisher/model names, determine matches. No body scan, API call,
Python SQL function, persisted classification or additional fetch is needed.
"""
from fnmatch import translate
import re


LABEL='model update'
MODELS=('model','models')
ANNOUNCEMENTS=('announce','announces','announced','introducing','introduce','introduces','introduced',
    'launch','launches','launched','release','releases','released','unveil','unveils','unveiled',
    'debut','debuts','debuted','expand','expands','expanded')
NON_AI=('business','pricing','operating','financial','subscription','revenue','valuation','risk',
    'car','vehicle','truck','iphone','smartphone','laptop')
EXCLUSIONS=tuple(prefix+' '+model for prefix in NON_AI for model in MODELS)


def _pattern(phrase):return '*[^a-z0-9]'+phrase+'[^a-z0-9]*'


def _compile(phrases):
    return tuple(re.compile(translate(_pattern(phrase).replace('[^','[!'))) for phrase in phrases)


_MODELS,_ANNOUNCEMENTS,_EXCLUSIONS=map(_compile,(MODELS,ANNOUNCEMENTS,EXCLUSIONS))


def headline_match(title):
    text=(' '+title.casefold()+' ').split('\x00',1)[0]
    if 'model' not in text:return ''
    if (any(rule.fullmatch(text) for rule in _MODELS) and
            any(rule.fullmatch(text) for rule in _ANNOUNCEMENTS) and
            not any(rule.fullmatch(text) for rule in _EXCLUSIONS)):
        return LABEL
    return ''


def sql_match(column):
    """Fixed native expression; column is a code-owned casefolded identifier."""
    def literal(value):return "'"+value.replace("'","''")+"'"
    def matches(phrases):
        return '('+' OR '.join('model_headline GLOB '+literal(_pattern(phrase)) for phrase in phrases)+')'
    # Removing the final s in every "models" occurrence preserves the same
    # ASCII word boundaries: only model/models can become the word "model".
    # Longer words stay longer words, including modelss and modelsmodels.
    # This halves the singular/plural exclusion probes. Reject them before
    # scanning announcement verbs, without changing which headlines match.
    result=('CASE WHEN '+matches(('model',))+' AND NOT '+
        matches(tuple(prefix+' model' for prefix in NON_AI))+' AND '+matches(ANNOUNCEMENTS)+
        ' THEN '+literal(LABEL)+" ELSE '' END")
    # LIMIT keeps this one-row correlated projection from being flattened.
    # Reuse one padded/normalized value, not a replace/allocation per GLOB.
    # There is no materialized archive, persistent classification or SQL UDF.
    return ("CASE WHEN instr("+column+",'model')=0 THEN '' ELSE (SELECT "+result+
        " FROM (SELECT (' ' || replace("+column+",'models','model') || ' ') AS model_headline LIMIT 1)) END")
