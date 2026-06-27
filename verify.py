import boto3

session = boto3.Session(profile_name='ocr-textract-test')
sts = session.client('sts')
print(sts.get_caller_identity())