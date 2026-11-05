"""Bound JSON input before parsing, including requests without Content-Length."""
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse


class BodyLimitMiddleware:
    def __init__(self,app,max_bytes=512000):self.app,self.max_bytes=app,max_bytes

    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        lengths=[value for key,value in scope.get('headers',[]) if key.lower()==b'content-length']
        try:
            if len(lengths)>1:raise ValueError('duplicate content length')
            length=int(lengths[0]) if lengths else 0
            if length<0:raise ValueError('invalid content length')
        except ValueError:
            return await JSONResponse({'code':40001,'message':'请求长度无效'},status_code=400)(scope,receive,send)
        if length>self.max_bytes:
            return await JSONResponse({'code':40001,'message':'请求内容过长'},status_code=413)(scope,receive,send)
        size=0
        async def bounded_receive():
            nonlocal size
            message=await receive()
            if message['type']=='http.request':
                size+=len(message.get('body',b''))
                if size>self.max_bytes:raise HTTPException(413,'请求内容过长')
            return message
        await self.app(scope,bounded_receive,send)
