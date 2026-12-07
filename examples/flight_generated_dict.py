def run(_d,tables=None):
 _d=_d['index']
 _c0=[]
 _c1=[]
 _c2=[]
 _c3=[]
 _c4=[]
 _c5=[]
 _c6=[]
 _c7=[]
 _c8=[]
 for R in _d:
  _a=R[5]['a']
  _a1=_a[1]
  _a2=_a[2]
  hour=_a
  hourA=_a1
  hourB=_a2
  _c0.append(hour)
  _c1.append(hourA)
  _c2.append(hourB)
  _c3.append(R[2])
  _c4.append(str(_a1) + str(hourB))
  _c5.append(hourA + hourB)
  _c6.append(_a2 + _a1)
  _c7.append(hour[2] + 123)
  _c8.append(hour[3][2] + hour[3][1])
 return {'hour':_c0,'hourA':_c1,'hourB':_c2,'hourC':_c3,'hourD':_c4,'hourE':_c5,'hourF':_c6,'hourG':_c7,'hourH':_c8}
