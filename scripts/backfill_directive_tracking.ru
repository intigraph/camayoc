PREFIX a: <{namespace}>
PREFIX q: <https://w3id.org/intigraph/quechua/ns#>
INSERT { GRAPH ?source { ?directive q:aboutWorkItem ?item } }
WHERE {
  VALUES ?source { <urn:quipu:graph:root> <{declared}> }
  VALUES ?types { <urn:quipu:graph:root> <{declared}> }
  VALUES ?board { <urn:quipu:graph:root> <{declared}> }
  GRAPH ?source { ?directive a:trackedBy ?item }
  GRAPH ?types { ?directive a a:Directive }
  GRAPH ?board { ?item a a:WorkItem }
  FILTER(isIRI(?directive) && isIRI(?item))
  FILTER NOT EXISTS {
    VALUES ?trusted { <urn:quipu:graph:root> <{declared}> }
    GRAPH ?trusted { ?directive q:aboutWorkItem ?existing }
  }
  FILTER NOT EXISTS {
    VALUES ?trusted { <urn:quipu:graph:root> <{declared}> }
    GRAPH ?trusted { ?directive a:trackedBy ?other }
    FILTER(!sameTerm(?other, ?item))
  }
}
