"""The interview's block kinds, in one place (mirrored in legacy_react_client/src/lib/blockKinds.js).

question: a question with a text answer. table: rows under the given columns (answer = JSON rows). chart: a table
drawn as a chart (settings.chartType). note: guidance for the seller, nothing to answer. image: a picture with a
caption (the prompt), nothing to answer.
"""
BLOCK_KINDS = ('question', 'note', 'table', 'chart', 'image')
ANSWERABLE_KINDS = ('question', 'table', 'chart')  # the seller answers these; they count toward completion
TABULAR_KINDS = ('table', 'chart')  # answer = JSON rows under `columns`
CAPTION_OPTIONAL_KINDS = ('chart', 'image')  # saved even with no text: the picture or the data is the content
CHART_TYPES = ('bar', 'line', 'pie')


def answerable(kind):
    return (kind or 'question') in ANSWERABLE_KINDS


def tabular(kind):
    return kind in TABULAR_KINDS
