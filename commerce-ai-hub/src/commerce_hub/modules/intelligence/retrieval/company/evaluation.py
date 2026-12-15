"""Evaluation only: compare retrieval channels without confusing similarity with correctness."""

def summarize(rows):
    positives = [row for row in rows if row['expectedDocumentId'] is not None]
    negatives = [row for row in rows if row['expectedDocumentId'] is None]
    correct = sum(any(hit['documentId'] == row['expectedDocumentId']
                      and hit['section'] == row['expectedSection'] for hit in row['hits'][:5])
                  for row in positives)
    return {'positiveCount':len(positives), 'recallAt5':correct/len(positives) if positives else None,
            'negativeCount':len(negatives),
            'noAnswerAccuracy':sum(not row['hits'] for row in negatives)/len(negatives) if negatives else None}
