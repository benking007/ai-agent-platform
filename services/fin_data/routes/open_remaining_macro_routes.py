"""Fixed native macro reads; collection and migrations are always offline."""
from fastapi import APIRouter,HTTPException,Request
from open_products.remaining_macro_profiles import NUMBERS
from routes.open_supplementary_routes import query_native

router=APIRouter(prefix='/api/open-data/v1/remaining-macro',tags=['open-native-macro'])

@router.get('/{number}')
def remaining_macro(number:int,request:Request):
    if number not in NUMBERS:raise HTTPException(404,'Unknown macro product')
    return query_native(number,request)
